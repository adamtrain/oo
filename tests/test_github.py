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
    **MORE,
    "baseRefName": "main",
    "additions": 335,
    "deletions": 53,
    "changedFiles": 4,
    "mergeStateStatus": "BLOCKED",
    "autoMergeRequest": {"enabledAt": "2026-09-30T12:00:00Z"},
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
    "reviewRequests": {
        "nodes": [
            {"requestedReviewer": {"name": "platform"}},
            {"requestedReviewer": {"login": "sam"}},
        ]
    },
    "latestReviews": {
        "nodes": [
            {
                "state": "APPROVED",
                "submittedAt": "2026-09-30T10:00:00Z",
                "author": {"login": "sam"},
            },
        ]
    },
    "reviews": {
        "nodes": [
            {
                "state": "APPROVED",
                "submittedAt": "2026-09-30T10:00:00Z",
                "body": "",
                "author": {"login": "sam"},
            },
            {
                "state": "COMMENTED",
                "submittedAt": "2026-09-30T09:00:00Z",
                "body": "A few notes.",
                "author": {"login": "alex"},
            },
        ]
    },
    "comments": {
        "nodes": [
            {
                "createdAt": "2026-09-30T08:00:00Z",
                "body": "Looks risky.",
                "author": {"__typename": "User", "login": "alex"},
            },
            {
                "createdAt": "2026-09-30T11:00:00Z",
                "body": "## Report\nlots",
                "author": {"__typename": "Bot", "login": "greptile"},
            },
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
    assert (found.number, found.title, found.base) == (12, "Add the export", "main")
    assert (found.additions, found.deletions, found.files) == (335, 53, 4)
    assert found.conflicts and found.blocked and found.auto_merge and found.queued is None
    # The ones that want looking at come first.
    assert found.checks == (
        github.Check("buildkite/web", "failed", "https://buildkite.com/b/1"),
        github.Check("lint", "running", ""),
        github.Check("unit", "passed", "u1"),
        github.Check("docs", "skipped", ""),
    )
    assert found.tally == github.Checks("failing", passed=1, failed=1, running=1, skipped=1)
    # Someone who's answered isn't still being asked.
    assert [(r.name, r.state) for r in found.reviewers] == [
        ("sam", "approved"),
        ("platform", "asked"),
    ]
    assert [(r.kind, r.author, r.body) for r in found.remarks] == [
        ("comment", "alex", "Looks risky."),
        ("review", "alex", "A few notes."),
        ("thread", "alex", "Why not reuse?"),
        ("comment", "greptile", "## Report\nlots"),
    ]
    thread = found.remarks[2]
    assert (thread.where, thread.resolved, thread.replies) == ("src/a.py:12", False, 2)
    assert found.remarks[3].bot and not found.remarks[0].bot


def test_detail_says_when_github_wont(gh):
    gh.answer = {"errors": [{"message": "Could not resolve to a PullRequest"}]}
    with pytest.raises(GitHubError, match="Could not resolve"):
        github.detail("https://github.com/acme/widgets.git", 99)
    with pytest.raises(GitHubError, match="isn't on GitHub"):
        github.detail("https://gitlab.com/acme/widgets.git", 1)
