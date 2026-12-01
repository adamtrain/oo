from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime

import pytest
from conftest import raw_env

from oo import github
from oo.envs import Env
from oo.github import GitHubError, PullRequest


@pytest.mark.parametrize(
    ("node", "state"),
    [
        ({"state": "OPEN", "isDraft": True}, "draft"),
        ({"state": "OPEN", "reviewDecision": "REVIEW_REQUIRED"}, "open"),
        ({"state": "OPEN", "reviewDecision": "APPROVED"}, "approved"),
        ({"state": "OPEN", "reviewDecision": "CHANGES_REQUESTED"}, "changes requested"),
        ({"state": "MERGED", "reviewDecision": "APPROVED"}, "merged"),
        ({"state": "CLOSED"}, "closed"),
    ],
)
def test_pull_request_state(node, state):
    assert PullRequest.from_json({"number": 1, **node}).state == state


@pytest.mark.parametrize("reviews", ["latestReviews", "standing"])
def test_changes_are_requested_until_whoever_asked_is_asked_to_review_again(reviews):
    def state(decision: str, *latest: str) -> str:
        pr = {"number": 1, "state": "OPEN", "reviewDecision": decision}
        return PullRequest.from_json(
            {**pr, reviews: {"nodes": [{"state": s} for s in latest]}}
        ).state

    assert state("CHANGES_REQUESTED", "APPROVED", "CHANGES_REQUESTED") == "changes requested"
    # GitHub leaves out the review of anyone asked again, and goes on saying changes are
    # requested all the same. They aren't: it's waiting on that reviewer, not on you.
    assert state("CHANGES_REQUESTED") == "open"
    assert state("CHANGES_REQUESTED", "COMMENTED") == "open"
    # Where reviews aren't required GitHub decides nothing, and a request still stands.
    assert state("", "CHANGES_REQUESTED") == "changes requested"
    assert state("APPROVED", "APPROVED", "CHANGES_REQUESTED") == "changes requested"
    draft = {"number": 1, "state": "OPEN", "isDraft": True}
    asked = {reviews: {"nodes": [{"state": "CHANGES_REQUESTED"}]}}
    assert PullRequest.from_json({**draft, **asked}).state == "draft"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://github.com/acme/widgets.git", ("acme", "widgets")),
        ("https://github.com/acme/widgets", ("acme", "widgets")),
        ("git@github.com:acme/widgets.git", ("acme", "widgets")),
        ("https://gitlab.com/acme/widgets.git", None),
    ],
)
def test_repo_from_clone_url(url, expected):
    assert github._repo(url) == expected


class FakeGh:
    """Records each call and answers with whatever `answer` holds."""

    def __init__(self):
        self.calls: list[list[str]] = []
        self.answer: dict = {}

    def run(self, args, **kwargs):
        self.calls.append(args)
        return subprocess.CompletedProcess(args, 0, json.dumps(self.answer), "")


@pytest.fixture
def gh(monkeypatch):
    fake = FakeGh()
    monkeypatch.setattr(github.shutil, "which", lambda name: "/usr/bin/gh")
    monkeypatch.setattr(github.subprocess, "run", fake.run)
    return fake


def test_one_query_per_repo_with_prs_and_push_status(gh):
    envs = [
        Env.from_json(raw_env("e0", "sam/a", commit="a" * 40)),
        Env.from_json(raw_env("e1", "sam/b", commit="b" * 40)),
        Env.from_json(raw_env("e2", "sam/c", commit="not-a-sha")),
    ]
    gh.answer = {
        "data": {
            "repository": {
                "p0": {"nodes": [{"number": 7, "state": "MERGED", "url": "u"}]},
                "c0": {"oid": "a" * 40},
                "p1": {"nodes": []},
                "c1": None,
                "p2": {"nodes": []},
            }
        }
    }
    statuses = github.lookup(envs)
    assert len(gh.calls) == 1
    assert "-f" in gh.calls[0] and "b1=sam/b" in gh.calls[0]
    assert statuses["e0"].pr == PullRequest(number=7, state="merged", url="u")
    assert statuses["e0"].pushed is True
    assert (statuses["e1"].pr, statuses["e1"].pushed) == (None, False)
    assert statuses["e2"].pushed is None


def test_main_gets_left_out(gh):
    envs = [Env.from_json(raw_env("e0", "main")), Env.from_json(raw_env("e1", "sam/a"))]
    gh.answer = {"data": {"repository": {"p0": {"nodes": []}, "c0": {"oid": "a" * 40}}}}
    statuses = github.lookup(envs)
    assert [arg for arg in gh.calls[0] if arg.startswith("b")] == ["b0=sam/a"]
    assert list(statuses) == ["e1"]


def test_graphql_errors_become_github_errors(gh):
    gh.answer = {"data": {"repository": None}, "errors": [{"message": "Could not resolve"}]}
    with pytest.raises(GitHubError, match="Could not resolve"):
        github.lookup([Env.from_json(raw_env("e0", "sam/a"))])


def test_no_gh_means_no_lookup(monkeypatch):
    monkeypatch.setattr(github.shutil, "which", lambda name: None)
    with pytest.raises(github.NoGh):
        github.lookup([])


def run(name: str, conclusion: str | None, run_id: int = 0, workflow: str = "ci") -> dict:
    """One run of a check, as GitHub sends it. Later runs have higher IDs."""
    return {
        "__typename": "CheckRun",
        "name": name,
        "status": "COMPLETED" if conclusion else "IN_PROGRESS",
        "conclusion": conclusion,
        "databaseId": run_id,
        "checkSuite": {"workflowRun": {"event": "pull_request", "workflow": {"name": workflow}}},
    }


def checked(*contexts: dict) -> dict:
    """A pull request's latest commit, with these checks on it."""
    rollup = {"state": "FAILURE", "contexts": {"nodes": list(contexts)}}
    return {"commits": {"nodes": [{"commit": {"statusCheckRollup": rollup}}]}}


MORE = {
    "number": 12,
    "state": "OPEN",
    "reviewDecision": "REVIEW_REQUIRED",
    "url": "https://github.com/acme/widgets/pull/12",
    "title": "Add the export",
    "mergeable": "CONFLICTING",
    "updatedAt": "2026-09-30T12:00:00Z",
    "comments": {"totalCount": 4},
    "reviewRequests": {"totalCount": 3},
    "latestReviews": {
        "nodes": [
            {"state": "APPROVED", "author": {"login": "sam"}},
            {"state": "CHANGES_REQUESTED", "author": {"login": "alex"}},
            {"state": "COMMENTED", "author": None},
        ]
    },
    "reviewThreads": {"nodes": [{"isResolved": True}, {"isResolved": False}]},
    **checked(
        run("unit", "SUCCESS"),
        run("lint", None),
        run("docs", "SKIPPED"),
        # Run again after it was cancelled: only the later run says how things stand.
        run("labels", "CANCELLED", 1),
        run("labels", "SUCCESS", 2),
        {"__typename": "StatusContext", "context": "buildkite/web", "state": "FAILURE"},
    ),
}


def test_a_pull_request_asked_about_in_full_comes_with_its_checks_and_reviews():
    pr = PullRequest.from_json(MORE)
    assert (pr.title, pr.conflicts, pr.comments) == ("Add the export", True, 4)
    assert pr.updated == datetime(2026, 9, 30, 12, 0, tzinfo=UTC)
    assert pr.checks == github.Checks("failing", passed=2, failed=1, running=1, skipped=1)
    assert pr.checks.total == 4  # the skipped ones don't count
    assert pr.reviews == github.Reviews(
        approved=("sam",), changes=("alex",), commented=("someone",), waiting=3, threads=1
    )
    assert pr.open and not pr.ready


def test_a_pull_request_knows_whose_it_is_and_whether_updating_it_would_help():
    mine = {"id": "PR_12", "headRefOid": "c" * 40, "viewerDidAuthor": True}
    pr = PullRequest.from_json({**MORE, **mine})
    assert (pr.id, pr.head, pr.mine) == ("PR_12", "c" * 40, True)
    # Its checks have failed, so updating its branch would run them again.
    assert pr.failing and not PullRequest.from_json(MORE).mine
    # Not in the merge queue, once it's merged, or while nothing has failed.
    assert not PullRequest.from_json({**MORE, "mergeQueueEntry": {"position": 1}}).failing
    assert not PullRequest.from_json({**MORE, "state": "MERGED"}).failing
    assert not PullRequest.from_json({**MORE, **checked(run("unit", None))}).failing


def test_updating_a_branch_merges_its_base_in_unless_told_to_rebase(gh):
    gh.answer = {"data": {"updatePullRequestBranch": {"pullRequest": {"number": 12}}}}
    github.update_branch("PR_12", "c" * 40)
    assert gh.calls[0][:3] == ["gh", "api", "graphql"]
    assert "updatePullRequestBranch" in gh.calls[0][4]
    # Only if the branch is still at the commit that was failing.
    said = ["-f", "id=PR_12", "-f", "method=MERGE", "-f", f"head={'c' * 40}"]
    assert gh.calls[0][5:] == said
    github.update_branch("PR_12", method="rebase")
    assert gh.calls[1][5:] == ["-f", "id=PR_12", "-f", "method=REBASE"]


def test_github_says_when_it_wont_update_a_branch(gh):
    gh.answer = {
        "data": {"updatePullRequestBranch": None},
        "errors": [{"message": "There are no new commits on the base branch."}],
    }
    with pytest.raises(github.UpToDate, match="no new commits"):
        github.update_branch("PR_12")
    gh.answer = {"errors": [{"message": "merge conflict between base and head"}]}
    with pytest.raises(GitHubError, match="merge conflict") as refused:
        github.update_branch("PR_12")
    assert not isinstance(refused.value, github.UpToDate)
    with pytest.raises(GitHubError, match="which pull request"):
        github.update_branch("")
    assert len(gh.calls) == 2


def commit(oid: str, when: str, generated: bool = False) -> dict:
    by = {"name": "GitHub", "email": "noreply@github.com"} if generated else {"name": "Sam"}
    parents = {"totalCount": 2 if generated else 1}
    return {"commit": {"oid": oid, "committedDate": when, "parents": parents, "committer": by}}


def approved_at(oid: str | None, *commits: dict, when: str = "2026-09-30T10:00:00Z") -> PullRequest:
    review = {"state": "APPROVED", "author": {"login": "sam"}, "submittedAt": when}
    review["commit"] = {"oid": oid} if oid else None
    return PullRequest.from_json(
        {
            "number": 1,
            "state": "OPEN",
            "reviewDecision": "APPROVED",
            "latestReviews": {"nodes": [review]},
            "recent": {"nodes": list(commits)},
        }
    )


def test_an_approval_goes_stale_once_work_is_pushed_after_it():
    first, work = commit("aaa", "2026-09-30T09:00:00Z"), commit("bbb", "2026-09-30T11:00:00Z")
    merge = commit("ccc", "2026-09-30T11:30:00Z", generated=True)
    current = approved_at("aaa", first)
    assert current.state == "approved" and current.reviews == github.Reviews(approved=("sam",))
    # GitHub bringing the branch up to date isn't work, and leaves the approval standing.
    assert approved_at("aaa", first, merge).state == "approved"
    stale = approved_at("aaa", first, merge, work)
    assert stale.state == "stale approval" and stale.open and not stale.ready
    assert stale.reviews == github.Reviews(stale=("sam",))


def test_an_approval_of_a_commit_thats_gone_goes_by_when_it_was_given():
    rebased = commit("ddd", "2026-09-30T11:00:00Z")
    assert approved_at("aaa", rebased).state == "stale approval"
    assert approved_at(None, rebased).state == "stale approval"
    assert approved_at("aaa", rebased, when="2026-09-30T11:05:00Z").state == "approved"


def test_a_pull_request_in_the_merge_queue_knows_its_place():
    entry = {"position": 3, "mergeQueue": {"entries": {"totalCount": 22}}}
    queued = PullRequest.from_json({"number": 1, "state": "OPEN", "mergeQueueEntry": entry})
    assert (queued.queued, queued.queue) == (3, 22)
    waiting = PullRequest.from_json({"number": 1, "state": "OPEN", "mergeQueueEntry": None})
    assert (waiting.queued, waiting.queue) == (None, 0)


def test_a_pull_request_asked_about_briefly_has_neither():
    pr = PullRequest.from_json({"number": 1, "state": "OPEN", "url": "u"})
    assert pr.checks is None and pr.reviews is None and not pr.ready


def test_ready_means_approved_passing_and_clear():
    passing = checked(run("unit", "SUCCESS"))
    approved = {"number": 1, "state": "OPEN", "reviewDecision": "APPROVED", "latestReviews": {}}
    assert PullRequest.from_json({**approved, **passing}).ready
    assert not PullRequest.from_json({**approved, **passing, "mergeable": "CONFLICTING"}).ready
    assert not PullRequest.from_json({**approved}).ready  # nothing known about its checks
    # A thread nobody has resolved doesn't stop GitHub merging it.
    open_thread = {"reviewThreads": {"nodes": [{"isResolved": False}]}}
    assert PullRequest.from_json({**approved, **passing, **open_thread}).ready


def test_only_the_checks_a_merge_waits_on_count():
    def status(name: str, state: str, required: bool = False) -> dict:
        return {
            "__typename": "StatusContext",
            "context": name,
            "state": state,
            "isRequired": required,
        }

    pr = checked(
        {**run("label policy", "SUCCESS"), "isRequired": True},
        {**run("flaky e2e", "FAILURE"), "isRequired": False},
        status("buildkite/pr", "PENDING", required=True),
        status("branch-freshness", "FAILURE"),
        status("coverage", "FAILURE"),
    )
    # GitHub says which are required of it. The optional ones failing change nothing.
    assert [(c.name, c.state) for c in github._checks(pr)] == [
        ("buildkite/pr", "running"),
        ("label policy", "passed"),
    ]
    assert github.Checks.from_json(pr) == github.Checks("running", passed=1, running=1)
    # One that holds it up without being required is counted when it's named.
    named = github.Checks.from_json(pr, blocking=["Branch-Freshness"])
    assert named == github.Checks("failing", passed=1, failed=1, running=1)
    # Where nothing is required and nothing named, they all count.
    loose = checked(run("unit", "FAILURE"), status("coverage", "SUCCESS"))
    assert github.Checks.from_json(loose, blocking=["branch-freshness"]) == github.Checks(
        "failing", passed=1, failed=1
    )


def test_only_the_latest_run_of_each_check_counts():
    def checks(*contexts: dict) -> github.Checks | None:
        return PullRequest.from_json({"number": 1, "state": "OPEN", **checked(*contexts)}).checks

    # GitHub calls this failing, for the cancelled runs. The runs that replaced them passed.
    rerun = [run("tag", "CANCELLED", 1), run("tag", "CANCELLED", 3), run("tag", "SUCCESS", 5)]
    assert checks(*rerun) == github.Checks("passing", passed=1)
    assert checks(*reversed(rerun)) == github.Checks("passing", passed=1)
    assert checks(run("tag", "SUCCESS", 1), run("tag", "FAILURE", 2)) == (
        github.Checks("failing", failed=1)
    )
    # The same name in another workflow is another check.
    assert checks(run("gate", "SUCCESS", 1, "ci"), run("gate", "FAILURE", 2, "e2e")) == (
        github.Checks("failing", passed=1, failed=1)
    )
    assert checks() == github.Checks()


def test_checks_past_the_first_hundred_are_fetched_too(gh):
    first = checked(run("unit", "FAILURE", 1))
    rollup = first["commits"]["nodes"][0]["commit"]["statusCheckRollup"]
    rollup["contexts"]["pageInfo"] = {"hasNextPage": True, "endCursor": "abc"}
    pr = {"number": 12, "state": "OPEN", **first}
    gh.answer = {"data": {"repository": {"pullRequest": checked(run("unit", "SUCCESS", 2))}}}
    github._rest_of_checks(("acme", "widgets"), pr)
    assert gh.calls[0][-8:] == [
        "-f", "owner=acme", "-f", "name=widgets", "-F", "number=12", "-f", "after=abc",
    ]  # fmt: skip
    assert PullRequest.from_json(pr).checks == github.Checks("passing", passed=1)


def test_an_ignored_thread_isnt_counted_until_more_is_said_in_it():
    threads = [
        {"id": "T1", "isResolved": False, "comments": {"totalCount": 2}},
        {"id": "T2", "isResolved": False, "comments": {"totalCount": 1}},
    ]
    pr = {"number": 1, "state": "OPEN", "latestReviews": {}, "reviewThreads": {"nodes": threads}}

    def unresolved(ignored: dict[str, int]) -> int:
        reviews = PullRequest.from_json(pr, ignored).reviews
        return reviews.threads if reviews else -1

    assert unresolved({}) == 2
    assert unresolved({"T1": 2}) == 1
    assert unresolved({"T1": 1}) == 2  # someone has replied since it was ignored


def said(at: str, mine: bool = False, reacted: bool = False) -> dict:
    """A comment made at `at` o'clock, by you or not, that you may have put a reaction on."""
    groups = [{"viewerHasReacted": False}, {"viewerHasReacted": reacted}]
    return {"createdAt": f"2026-09-30T{at}:00Z", "viewerDidAuthor": mine, "reactionGroups": groups}


def threaded(*threads: dict, under: tuple[dict, ...] = ()) -> dict:
    """A pull request with these review threads, and these comments under it."""
    return {
        "number": 1,
        "state": "OPEN",
        "latestReviews": {},
        "comments": {"totalCount": len(under), "nodes": list(under)},
        "reviewThreads": {"nodes": list(threads)},
    }


def thread(id: str, *comments: dict, resolved: bool = False) -> dict:
    counted = {"totalCount": len(comments), "nodes": list(comments)}
    return {"id": id, "isResolved": resolved, "comments": counted}


def new(pr: dict, ignored: dict[str, int] | None = None) -> int:
    reviews = PullRequest.from_json(pr, ignored).reviews
    return reviews.new if reviews else -1


def test_a_comment_is_new_until_youve_said_something_since_or_reacted_to_it():
    # Nothing of yours anywhere: everything anyone else has said is new.
    assert new(threaded(thread("T1", said("09:00"), said("09:30")))) == 2
    # What came before your last comment isn't, whichever thread either was in.
    replied = threaded(
        thread("T1", said("09:00"), said("10:00", mine=True)),
        thread("T2", said("09:30"), said("11:00")),
    )
    assert new(replied) == 1
    # Nor is one you've put a reaction on, and what you said yourself never is.
    reacted = threaded(thread("T1", said("09:00", reacted=True), said("09:30", mine=True)))
    assert new(reacted) == 0
    assert new(threaded(thread("T1", said("09:00", reacted=True), said("09:30")))) == 1
    # A comment of yours under the pull request counts as having said something on it.
    assert new(threaded(thread("T1", said("09:00")), under=(said("09:15", mine=True),))) == 0
    assert new(threaded(thread("T1", said("09:00")), under=(said("08:00", mine=True),))) == 1
    assert new(threaded(thread("T1", said("09:00")), under=(said("09:15"),))) == 1


def test_what_people_say_under_a_pull_request_is_new_the_same_way():
    def under(*comments: dict) -> int:
        reviews = PullRequest.from_json(threaded(under=comments)).reviews
        return reviews.under if reviews else -1

    def by(kind: str | None, at: str = "09:00", **more: bool) -> dict:
        author = {"__typename": kind, "login": "x"} if kind else None
        return {**said(at, **more), "author": author}

    assert under(by("User"), by("User", "09:30")) == 2
    # What a program wrote isn't counted. Where GitHub doesn't say who wrote it, it is.
    assert under(by("User"), by("Bot"), by(None), said("09:00")) == 3
    assert under(by("User"), by("User", "10:00", mine=True), by("User", "11:00")) == 1
    assert under(by("User", reacted=True), by("User", mine=True)) == 0
    # A reply of yours in a review thread is your last word on these too.
    replied = thread("T1", said("10:00", mine=True))
    assert PullRequest.from_json(threaded(replied, under=(by("User"),))).reviews.under == 0
    # They're counted apart from the ones in threads, where a program's do count.
    pr = threaded(thread("T1", by("Bot")), under=(by("Bot"), by("User")))
    reviews = PullRequest.from_json(pr).reviews
    assert (reviews.new, reviews.under) == (1, 1)


def test_only_comments_in_threads_that_are_unresolved_and_not_ignored_are_new():
    pr = threaded(
        thread("T1", said("09:00"), resolved=True),
        thread("T2", said("09:00"), said("09:10")),
        thread("T3", said("09:20")),
    )
    assert new(pr) == 3
    assert new(pr, {"T2": 2}) == 1
    assert new(pr, {"T2": 1}) == 3  # more has been said in it since it was ignored
    # What you said in a resolved thread still counts as your last word on the pull request.
    yours = thread("T1", said("09:15", mine=True), resolved=True)
    assert new(threaded(yours, thread("T2", said("09:00"), said("09:30")))) == 1
    # What GitHub wasn't asked for is nothing new.
    brief = {"id": "T1", "isResolved": False, "comments": {"totalCount": 2}}
    assert new(threaded(brief)) == 0


def test_lookup_asks_for_more_only_when_told_to(gh):
    brief = {"number": 7, "state": "OPEN", "url": "u"}
    gh.answer = {"data": {"repository": {"p0": {"nodes": [brief]}, "q0": {**MORE, "number": 7}}}}
    env = Env.from_json(raw_env("1", "sam/feat"))
    found = github.lookup([env])["1"].pr
    assert found is not None and found.checks is None and len(gh.calls) == 1
    assert "statusCheckRollup" not in " ".join(gh.calls[0])
    # The rest is asked once its number is known: which checks are required goes by that.
    found = github.lookup([env], more=True)["1"].pr
    assert found is not None and found.checks is not None
    assert "statusCheckRollup" not in " ".join(gh.calls[1])
    asked = " ".join(gh.calls[2])
    assert "q0: pullRequest(number: 7)" in asked and "isRequired(pullRequestNumber: 7)" in asked


def test_lookup_says_how_long_the_merge_queue_is(gh):
    env = Env.from_json(raw_env("1", "sam/feat"))
    gh.answer = {"data": {"repository": {"p0": {"nodes": []}, "queue": None}}}
    assert github.lookup([env], more=True)["1"].queue is None  # a repository without one
    assert "mergeQueue { entries" in " ".join(gh.calls[0])
    queue = {"entries": {"totalCount": 37}}
    gh.answer = {"data": {"repository": {"p0": {"nodes": []}, "queue": queue}}}
    assert github.lookup([env], more=True)["1"].queue == 37


DETAIL = {
    "number": 12,
    "state": "OPEN",
    "url": "https://github.com/acme/widgets/pull/12",
    "mergeQueueEntry": None,
    "commits": {
        "nodes": [
            {
                "commit": {
                    "statusCheckRollup": {
                        "state": "FAILURE",
                        "contexts": {
                            "nodes": [
                                {
                                    "__typename": "CheckRun",
                                    "name": "unit",
                                    "conclusion": "SUCCESS",
                                    "detailsUrl": "u1",
                                },
                                {
                                    "__typename": "CheckRun",
                                    "name": "lint",
                                    "status": "IN_PROGRESS",
                                    "conclusion": None,
                                },
                                {"__typename": "CheckRun", "name": "docs", "conclusion": "SKIPPED"},
                                {
                                    "__typename": "StatusContext",
                                    "context": "buildkite/web",
                                    "state": "FAILURE",
                                    "targetUrl": "https://buildkite.com/b/1",
                                },
                            ]
                        },
                    }
                }
            }
        ]
    },
    "reviewThreads": {
        "nodes": [
            {
                "isResolved": False,
                "path": "src/a.py",
                "line": 12,
                "comments": {
                    "totalCount": 3,
                    "nodes": [
                        {
                            "createdAt": "2026-09-30T09:30:00Z",
                            "body": "Why not reuse?",
                            "author": {"login": "alex"},
                        },
                        {
                            "createdAt": "2026-09-30T09:45:00Z",
                            "body": "It can't be.",
                            "author": {"login": "sam"},
                        },
                    ],
                },
            },
            {
                "isResolved": True,
                "path": "b.py",
                "comments": {
                    "totalCount": 1,
                    "nodes": [
                        {
                            "createdAt": "2026-09-30T08:00:00Z",
                            "body": "## Report\nlots",
                            "author": {"__typename": "Bot", "login": "greptile"},
                        }
                    ],
                },
            },
        ]
    },
}


def test_a_pull_request_in_full(gh):
    gh.answer = {"data": {"repository": {"pullRequest": DETAIL}}}
    found = github.detail("https://github.com/acme/widgets.git", 12)
    assert gh.calls[0][-6:] == ["-f", "owner=acme", "-f", "name=widgets", "-F", "number=12"]
    assert (found.number, found.state, found.queued) == (12, "open", None)
    assert found.url == "https://github.com/acme/widgets/pull/12"
    # Only what the details show is asked for: the list has the rest already.
    assert "latestReviews" not in gh.calls[0][4] and "reviewThreads" in gh.calls[0][4]
    # The ones that want looking at come first.
    assert found.checks == (
        github.Check("buildkite/web", "failed", "https://buildkite.com/b/1"),
        github.Check("lint", "running", ""),
        github.Check("unit", "passed", "u1"),
        github.Check("docs", "skipped", ""),
    )
    # Its threads come oldest first, each with where it is and what was said in reply.
    assert [(t.kind, t.author, t.body, t.where) for t in found.threads] == [
        ("thread", "greptile", "## Report\nlots", "b.py"),
        ("thread", "alex", "Why not reuse?", "src/a.py:12"),
    ]
    report, thread = found.threads
    # Nothing of yours is on it, so both of what was said in the open thread is new to you.
    assert (thread.new, report.new) == (2, 0)
    assert (thread.resolved, thread.replies, thread.bot) == (False, 2, False)
    assert [(r.kind, r.author, r.body) for r in thread.follows] == [
        ("comment", "sam", "It can't be.")
    ]
    assert report.resolved and report.bot and found.unresolved == (thread,)


def test_detail_says_when_github_wont(gh):
    gh.answer = {"errors": [{"message": "Could not resolve to a PullRequest"}]}
    with pytest.raises(GitHubError, match="Could not resolve"):
        github.detail("https://github.com/acme/widgets.git", 99)
    with pytest.raises(GitHubError, match="isn't on GitHub"):
        github.detail("https://gitlab.com/acme/widgets.git", 1)
