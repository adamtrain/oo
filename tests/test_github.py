from __future__ import annotations

import json
import re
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
    assert github.repo_of(url) == expected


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
        approved=("sam",),
        changes=("alex",),
        commented=("someone",),
        waiting=3,
        short=True,  # GitHub has it that review is still required
        threads=1,
    )
    assert pr.open and not pr.ready


def test_a_pull_request_knows_whose_it_is_and_whether_updating_it_would_help():
    mine = {"id": "PR_12", "headRefOid": "c" * 40, "viewerDidAuthor": True}
    pr = PullRequest.from_json({**MORE, **mine})
    assert (pr.id, pr.head, pr.mine) == ("PR_12", "c" * 40, True)
    # Where its base has got to says when there's something new to update it with. A base
    # that's been deleted has got nowhere.
    based = PullRequest.from_json({**MORE, "baseRef": {"target": {"oid": "b" * 40}}})
    assert (based.base, pr.base) == ("b" * 40, "")
    assert PullRequest.from_json({**MORE, "baseRef": None}).base == ""
    assert "baseRef { target { oid } }" in github.MORE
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


def test_a_pull_request_knows_whether_github_is_to_merge_it_itself():
    waiting = {"autoMergeRequest": {"enabledAt": "2026-09-30T12:00:00Z"}}
    assert PullRequest.from_json({**MORE, **waiting}).automerge
    assert not PullRequest.from_json({**MORE, "autoMergeRequest": None}).automerge
    assert not PullRequest.from_json(MORE).automerge


def test_auto_merge_is_turned_on_the_way_the_repository_merges_and_off_again(gh):
    gh.answer = {
        "data": {
            "node": {"repository": {"viewerDefaultMergeMethod": "SQUASH"}},
            "enablePullRequestAutoMerge": {"pullRequest": {"number": 12}},
            "disablePullRequestAutoMerge": {"pullRequest": {"number": 12}},
        }
    }
    github.auto_merge("PR_12")
    asked, turned_on = gh.calls
    assert "viewerDefaultMergeMethod" in asked[4]
    assert "enablePullRequestAutoMerge" in turned_on[4]
    assert turned_on[5:] == ["-f", "id=PR_12", "-f", "method=SQUASH"]
    github.auto_merge("PR_12", on=False)
    assert "disablePullRequestAutoMerge" in gh.calls[2][4]
    assert gh.calls[2][5:] == ["-f", "id=PR_12"]


def test_github_says_when_it_wont_turn_auto_merge_on(gh):
    gh.answer = {"errors": [{"message": "Pull request Pull request is in clean status"}]}
    with pytest.raises(github.Clean):
        github.auto_merge("PR_12")
    # With nothing said of how the repository merges, GitHub is left to choose.
    assert gh.calls[1][5:] == ["-f", "id=PR_12"]
    gh.answer = {"errors": [{"message": "Auto merge is not allowed for this repository"}]}
    with pytest.raises(GitHubError, match="not allowed") as refused:
        github.auto_merge("PR_12")
    assert not isinstance(refused.value, github.Clean)
    with pytest.raises(GitHubError, match="which pull request"):
        github.auto_merge("")


def test_a_pull_request_is_taken_out_of_the_merge_queue(gh):
    gh.answer = {"data": {"dequeuePullRequest": {"clientMutationId": None}}}
    github.dequeue("PR_12")
    assert "dequeuePullRequest" in gh.calls[0][4]
    assert gh.calls[0][5:] == ["-f", "id=PR_12"]
    gh.answer = {"errors": [{"message": "Pull request is not in the merge queue"}]}
    with pytest.raises(GitHubError, match="not in the merge queue"):
        github.dequeue("PR_12")


# What a merge queue that isn't GitHub's own leaves under a pull request, as it's first made.
BOX = """<!-- merge-queue:v1 -->
**Merge queue:** not queued — tick the box below to add this PR to the queue.

- [ ] Add to merge queue
- [ ] Jump to the front of the queue

<sub>Tick the first box to add this PR to the merge queue, and untick it to take it out.</sub>
"""
# And as one such queue has since come to word it, with its second box folded away.
FOLDED = (
    "<!-- merge-queue:v1 -->\n"
    "**Merge queue:** not queued — tick the box below to add this PR to the queue.\n"
    "\n"
    "- [ ] Add to merge queue\n"
    "\n"
    "<details><summary>Jump to the front of the queue</summary>\n"
    "\n"
    "Are you sure? This will restart ***EVERY SINGLE JOB*** that is in the queue, so "
    'don\'t do this willy nilly (normally, just for things like "fixing CI itself").\n'
    "\n"
    "- [ ] Jump to the front of the queue\n"
    "\n"
    "</details>\n"
    "\n"
    "<sub>Tick the first box to add this PR to the merge queue, and untick it to "
    "take it out. You can also comment `./queue`, `./jump` or `./dequeue`, or "
    "`./repost` to move this comment to the bottom.</sub>\n"
)
TICKED = BOX.replace("- [ ] Add", "- [x] Add")


def under(body: str, id: str = "IC_1", by: str = "Bot") -> dict:
    return {"id": id, "body": body, "author": {"__typename": by}}


def test_a_pull_request_knows_of_the_merge_queues_box_and_whether_its_ticked():
    def found(*comments: dict, **more: dict) -> tuple[str, bool, bool]:
        pr = PullRequest.from_json({**MORE, "comments": {"nodes": list(comments)}, **more})
        return pr.box, pr.ticked, pr.asked

    assert found(under(BOX)) == ("IC_1", False, False)
    assert found(under(TICKED)) == ("IC_1", True, True)
    # It's told by the box and the queue being named, so the rest can be worded anyhow.
    assert found(under("Merge queue\n\n* [X] Queue it\n")) == ("IC_1", True, True)
    assert found(under("- [x] Add to the merge-queue")) == ("IC_1", True, True)
    # Only the first box is gone by.
    jumping = BOX.replace("- [ ] Jump", "- [x] Jump")
    assert found(under(jumping)) == ("IC_1", False, False)
    # A person's comment isn't it, nor a program's that has boxes for something else, or
    # that names the queue with no box.
    assert found(under(TICKED, by="User")) == ("", False, False)
    assert found(under("- [x] Tests added\n\nThen it can go in the merge queue.")) == (
        "",
        False,
        False,
    )
    assert found(under("**Merge queue:** merged.")) == ("", False, False)
    assert found(under("Coverage is up."), under(TICKED, "IC_2")) == ("IC_2", True, True)
    # It's found among the first few under one with more than GitHub sends the last of.
    assert found(under("LGTM", by="User"), opening={"nodes": [under(TICKED, "IC_0")]})[0] == "IC_0"
    # Where there's a box, GitHub isn't the one merging, whatever it was told before.
    stale = {"autoMergeRequest": {"enabledAt": "2026-09-30T12:00:00Z"}}
    assert found(under(BOX), **stale) == ("IC_1", False, False)
    assert PullRequest.from_json({**MORE, **stale, "state": "OPEN"}).asked
    assert PullRequest(1, "open", "u", box="IC_1", ticked=True).merging
    assert not PullRequest(1, "merged", "u", box="IC_1", ticked=True).merging


def stands(line: str, ticked: bool = True) -> PullRequest:
    """A pull request whose comment from the merge queue says `line` of it."""
    body = (TICKED if ticked else BOX).replace(
        "not queued — tick the box below to add this PR to the queue.", line
    )
    return PullRequest.from_json({**MORE, "comments": {"nodes": [under(body)]}})


def test_the_merge_queues_comment_says_where_its_own_site_is():
    def site(line: str, number: int = 12) -> str:
        body = TICKED.replace("not queued — tick the box below to add this PR to the queue.", line)
        return PullRequest.from_json(
            {**MORE, "number": number, "comments": {"nodes": [under(body)]}}
        ).site

    link = "see its [position in the queue](https://zippy.example/prs/12)."
    assert site(f"queued — {link}") == "https://zippy.example"
    failed = "failed — queue CI failed on `89c1729`: [builds](https://ci.example/b/12345) failed;"
    assert site(f"{failed} {link}") == "https://zippy.example"
    assert site("queued — see its [position](https://zippy.example:8443/12/).") == (
        "https://zippy.example:8443"
    )
    # Not while it isn't in the queue, when the comment has no such link.
    assert site("not queued — tick the box below to add this PR to the queue.") == ""
    # Only a link to this pull request there, at a plain https address.
    assert site(f"queued — {link}", number=13) == ""
    assert site(f"queued — {link}", number=2) == ""
    for odd in (
        "http://zippy.example/prs/12",
        "https://zippy.example/prs/12?x=1",
        "https://user@zippy.example/prs/12",
        "https://zippy.example$(whoami)/prs/12",
        "//zippy.example/prs/12",
    ):
        assert site(f"queued — see its [position in the queue]({odd}).") == ""
    # And only from the line that says where it's got to, not from anywhere else in it.
    elsewhere = TICKED + "\nSee [its page](https://elsewhere.example/prs/12).\n"
    found = PullRequest.from_json({**MORE, "number": 12, "comments": {"nodes": [under(elsewhere)]}})
    assert found.box and found.site == ""


def test_the_merge_queues_comment_says_where_a_pull_request_has_got_to():
    def read(line: str, ticked: bool = True) -> tuple[str, bool, str]:
        found = stands(line, ticked)
        return found.stage, found.in_queue, found.dropped

    link = "see its [position in the queue](https://zippy.example/prs/12)."
    assert read(f"queued — {link}") == ("queued", True, "")
    assert read(f"testing — queue CI is running on `8b26f5d`; {link}") == ("testing", True, "")
    # It's in the queue for as long as the comment says so, whatever its box says: the
    # queue unticks the box itself as it comes to merge one.
    landing = stands(f"queued — {link}", ticked=False)
    assert landing.in_queue and landing.merging and not landing.asked and not landing.dropped
    # While the queue's own checks have failed on it, it's still in there, and troubled.
    failed = stands(
        f"failed — queue CI failed on `89c1729`: acme/builds\\-and\\-tests failed; {link}"
    )
    assert (failed.stage, failed.in_queue, failed.troubled) == ("failed", True, True)
    assert failed.note == "queue CI failed on 89c1729: acme/builds-and-tests failed"
    assert not stands(f"queued — {link}").troubled
    # Ticked and waiting to go in isn't in it, however the queue words that.
    assert read("waiting — waiting for the queue to choose its lanes.") == ("waiting", False, "")
    unqueued = "not queued — tick the box below to add this PR to the queue."
    assert read(unqueued) == ("not queued", False, "")
    assert stands(unqueued).asked and not stands(unqueued, ticked=False).asked
    assert read(unqueued, False) == ("not queued", False, "")
    # Once it's let go, the rest of the line is why, without the markup.
    conflict = "potential merge conflict with #9679, ahead of it in the queue"
    assert read(f"removed — {conflict}.", False) == ("removed", False, conflict)
    asked = "removed - removed from the queue by request (`sam`)."
    assert read(asked, False)[2] == "removed from the queue by request (sam)"
    # Only its first sentence, where it goes on.
    long = "removed — could not land: GitHub was too slow. This is not a problem with your PR."
    assert read(long, False)[2] == "could not land: GitHub was too slow"
    # A word of the queue's that oo doesn't know isn't taken for being in it, and a line
    # that isn't a word and then more is taken for nothing.
    assert read("merging — nearly there.") == ("merging", False, "")
    assert read("this pull request can't be queued until someone approves it") == ("", False, "")
    worded = PullRequest.from_json(
        {**MORE, "comments": {"nodes": [under("Status: in the queue\n\n- [x] Merge queue")]}}
    )
    assert (worded.ticked, worded.stage, worded.in_queue) == (True, "", False)
    # What's hidden in the comment that names the queue isn't the line.
    assert stands("queued").stage == "queued"


def test_in_a_merge_queue_that_isnt_githubs_a_pull_request_is_as_it_is_in_githubs():
    passing = {
        "commits": {
            "nodes": [
                {
                    "commit": {
                        "statusCheckRollup": {
                            "contexts": {
                                "nodes": [
                                    {
                                        "__typename": "CheckRun",
                                        "name": "unit",
                                        "status": "COMPLETED",
                                        "conclusion": "FAILURE",
                                    }
                                ]
                            }
                        }
                    }
                }
            ]
        }
    }
    taken = stands("testing — queue CI is running.")
    assert taken.merging and not taken.ready
    failed = PullRequest.from_json({**MORE, **passing, "comments": {"nodes": [under(TICKED)]}})
    assert failed.failing  # ticked, and still waiting to go in
    body = TICKED.replace("not queued — tick the box below to add this PR to the queue.", "queued")
    queued = {**MORE, **passing, "comments": {"nodes": [under(body)]}}
    assert not PullRequest.from_json(queued).failing
    found = github.parse_detail(queued)
    assert found.taken and found.in_queue and found.failed == ()
    assert not github.parse_detail(
        {**MORE, **passing, "comments": {"nodes": [under(TICKED)]}}
    ).taken


def test_the_merge_queues_comment_is_read_with_its_second_box_folded_away(gh):
    pr = PullRequest.from_json({**MORE, "comments": {"nodes": [under(FOLDED)]}})
    assert (pr.box, pr.ticked, pr.stage, pr.in_queue) == ("IC_1", False, "not queued", False)
    gh.answer = {
        "data": {
            "node": {"comments": {"nodes": [under(FOLDED)]}},
            "updateIssueComment": {"issueComment": {"id": "IC_1"}},
        }
    }
    github.tick("PR_12")
    sent = gh.calls[1][8].removeprefix("body=")
    assert sent == FOLDED.replace("- [ ] Add to merge queue", "- [x] Add to merge queue")
    assert sent.count("- [ ] Jump to the front of the queue") == 1


def test_the_latest_comment_with_the_merge_queues_box_is_the_one_that_counts():
    # The queue can be asked to post its comment again, at the bottom.
    comments = [under(BOX, "IC_1"), under("LGTM", "IC_2", by="User"), under(TICKED, "IC_3")]
    pr = PullRequest.from_json({**MORE, "comments": {"nodes": comments}})
    assert (pr.box, pr.ticked) == ("IC_3", True)
    opening = {"nodes": [under(BOX, "IC_0")]}
    pr = PullRequest.from_json({**MORE, "comments": {"nodes": comments}, "opening": opening})
    assert pr.box == "IC_3"


def test_the_merge_queues_box_is_never_judged():
    rewritten = {
        **under(TICKED),
        "createdAt": "2026-09-30T12:00:00Z",
        "lastEditedAt": "2026-10-01T12:00:00Z",
    }
    report = {**under("Coverage is up.", "IC_2"), "createdAt": "2026-09-30T12:00:00Z"}
    pr = {**MORE, "comments": {"nodes": [rewritten, report]}}
    assert [id for id, _ in PullRequest.from_json(pr, judged={}).unjudged] == ["IC_2"]
    assert [id for id, _ in github.parse_detail(pr, judged={}).unjudged] == ["IC_2"]


def test_ticking_the_merge_queues_box_changes_that_box_and_nothing_else(gh):
    other = under("Coverage is up.", "IC_0")
    gh.answer = {
        "data": {
            "node": {
                "opening": {"nodes": [other, under(BOX)]},
                "comments": {"nodes": [under(BOX)]},
            },
            "updateIssueComment": {"issueComment": {"id": "IC_1"}},
        }
    }
    assert github.tick("PR_12") == "IC_1"
    read, wrote = gh.calls
    assert "comments(first: 50)" in read[4] and read[5:] == ["-f", "id=PR_12"]
    assert "updateIssueComment" in wrote[4]
    assert wrote[5:] == ["-f", "id=IC_1", "-f", f"body={TICKED}"]
    # Unticking it puts it back as it was, leaving a ticked box further down alone.
    jumping = TICKED.replace("- [ ] Jump", "- [x] Jump")
    gh.answer["data"]["node"] = {"comments": {"nodes": [under(jumping)]}}
    github.tick("PR_12", on=False)
    assert gh.calls[3][5:] == [
        "-f",
        "id=IC_1",
        "-f",
        f"body={BOX.replace('- [ ] Jump', '- [x] Jump')}",
    ]
    # One that's already as it's wanted is left alone.
    github.tick("PR_12")
    assert len(gh.calls) == 5 and "updateIssueComment" not in gh.calls[4][4]


def test_github_says_when_the_merge_queues_box_cant_be_ticked(gh):
    gh.answer = {"data": {"node": {"comments": {"nodes": [under("Coverage is up.")]}}}}
    with pytest.raises(github.NoBox):
        github.tick("PR_12")
    assert len(gh.calls) == 1
    gh.answer = {
        "data": {"node": {"comments": {"nodes": [under(BOX)]}}},
        "errors": [{"message": "Must have push access"}],
    }
    with pytest.raises(GitHubError, match="push access") as refused:
        github.tick("PR_12")
    assert not isinstance(refused.value, github.NoBox)
    gh.answer = {"errors": [{"message": "Could not resolve to a node"}]}
    with pytest.raises(GitHubError, match="resolve"):
        github.tick("PR_12")
    with pytest.raises(GitHubError, match="which pull request"):
        github.tick("")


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
    reviews = PullRequest.from_json(threaded(replied, under=(by("User"),))).reviews
    assert reviews is not None and reviews.under == 0
    # They're counted apart from the ones in threads, where a program's do count.
    pr = threaded(thread("T1", by("Bot")), under=(by("Bot"), by("User")))
    reviews = PullRequest.from_json(pr).reviews
    assert reviews is not None and (reviews.new, reviews.under) == (1, 1)


AT = "2026-09-30T09:00:00Z"


def bot(id: str, at: str = "09:00", edited: str = "") -> dict:
    """A comment a program made at `at` o'clock, and may have rewritten since."""
    made = {**said(at), "id": id, "author": {"__typename": "Bot", "login": "greptile"}}
    return {**made, "lastEditedAt": f"2026-09-30T{edited}:00Z" if edited else None}


def counted(pr: dict, judged: dict | None) -> tuple[int, int, int, list[str]]:
    """Its unresolved threads, what's new in them and under it, and what wants judging."""
    found = PullRequest.from_json(pr, judged=judged)
    assert found.reviews is not None
    reviews = found.reviews
    return reviews.threads, reviews.new, reviews.under, [id for id, _ in found.unjudged]


def test_what_a_program_says_counts_only_once_its_judged_to_want_something():
    pr = threaded(thread("T1", bot("C1")), thread("T2", said("09:00")), under=(bot("C2"),))
    # With nobody judging, it's as it was: theirs count in threads and not under it.
    assert counted(pr, None) == (2, 2, 0, [])
    # With someone judging, theirs are held back until they've been judged.
    assert counted(pr, {}) == (1, 1, 0, ["C1", "C2"])
    assert PullRequest.from_json(pr, judged={}).unjudged == (("C1", AT), ("C2", AT))
    assert counted(pr, {"C1": (AT, True)}) == (2, 2, 0, ["C2"])
    assert counted(pr, {"C1": (AT, True), "C2": (AT, True)}) == (2, 2, 1, [])
    # Judged to want nothing, the thread is as good as ignored, and the comment isn't news.
    assert counted(pr, {"C1": (AT, False), "C2": (AT, False)}) == (1, 1, 0, [])


def test_a_programs_thread_counts_again_once_anyone_else_says_something_in_it():
    noise = {"C1": (AT, False)}
    assert counted(threaded(thread("T1", bot("C1"))), noise) == (0, 0, 0, [])
    answered = threaded(thread("T1", bot("C1"), said("09:30")))
    assert counted(answered, noise) == (1, 1, 0, [])
    # Your own reply counts as someone saying something: it's a thread you're in now.
    yours = threaded(thread("T1", bot("C1"), said("09:30", mine=True)))
    assert counted(yours, noise) == (1, 0, 0, [])
    # A program's reply in a person's thread is judged too, and only counts if it wants you.
    mixed = threaded(thread("T1", said("09:00"), bot("C1", "09:30")))
    assert counted(mixed, {}) == (1, 1, 0, ["C1"])
    assert counted(mixed, noise | {"C1": ("2026-09-30T09:30:00Z", True)}) == (1, 2, 0, [])


def test_a_comment_a_program_rewrites_is_judged_again_and_is_new_again():
    rewritten = bot("C1", "09:00", edited="11:00")
    pr = threaded(thread("T1", rewritten), under=(said("10:00", mine=True),))
    # What was made of it as it was first written no longer holds.
    assert counted(pr, {"C1": (AT, False)}) == (0, 0, 0, ["C1"])
    # You'd answered since it was made, but not since it was rewritten.
    assert counted(pr, {"C1": ("2026-09-30T11:00:00Z", True)}) == (1, 1, 0, [])
    made = threaded(thread("T1", bot("C1", "09:00")), under=(said("10:00", mine=True),))
    assert counted(made, {"C1": (AT, True)}) == (1, 0, 0, [])


def test_only_what_could_count_is_put_up_for_judging():
    pr = threaded(
        thread("T1", bot("C1"), resolved=True),
        thread("T2", bot("C2")),
        thread("T3", bot("C3")),
        under=(bot("C4", "08:00"), bot("C5", "12:00"), said("10:00", mine=True)),
    )
    # Not what's in a resolved thread or one you've ignored, nor what's under it from
    # before you last said something. A thread's own is, whenever it was said.
    assert counted(pr, {})[3] == ["C2", "C3", "C5"]
    found = PullRequest.from_json(pr, ignored={"T2": 1}, judged={})
    assert [id for id, _ in found.unjudged] == ["C3", "C5"]
    # Nor anything on a pull request that's merged or closed, or one GitHub gave no ID for.
    assert PullRequest.from_json({**pr, "state": "MERGED"}, judged={}).unjudged == ()
    nameless = {**bot("C9"), "id": None}
    assert counted(threaded(thread("T1", nameless)), {}) == (1, 1, 0, [])


def test_what_only_ever_reports_is_never_counted_nor_judged():
    # A code reviewer's summary, when its findings are in threads, and the merge queue saying
    # where it's got to. Claude has taken a summary saying all was well for a finding.
    summary_ = {**bot("C1"), "body": "<!-- greptile_summary -->\n\nSafe to merge."}
    queue = {**bot("C2"), "author": {"__typename": "Bot", "login": "merge-queue-prod"}}
    maintainers = {**bot("C3"), "body": "\n<!-- maintainers-comment -->\n<details>"}
    finding = {**bot("C4"), "body": "This can be None."}
    pr = threaded(under=(summary_, queue, maintainers, finding))
    assert counted(pr, {}) == (0, 0, 0, ["C4"])
    # Not even once something has made of one that it wants you.
    wanted = dict.fromkeys(("C1", "C2", "C3", "C4"), (AT, True))
    assert counted(pr, wanted) == (0, 0, 1, [])
    assert [id for id, _ in github.parse_detail({**pr, "url": "u"}, judged={}).unjudged] == ["C4"]
    # A person who happens to write the same is still a person.
    person = {**said("09:00"), "id": "C5", "body": "<!-- greptile_summary --> a question"}
    assert counted(threaded(under=(person,)), {}) == (0, 0, 1, [])


def test_the_details_say_which_of_a_programs_threads_are_set_aside_or_still_to_judge():
    def detailed(judged: dict | None) -> github.Remark:
        pr = {**threaded(thread("T1", bot("C1"))), "url": "u"}
        [found] = github.parse_detail(pr, judged=judged).threads
        return found

    assert (detailed(None).aside, detailed(None).pending, detailed(None).new) == (False, False, 1)
    waiting = detailed({})
    assert (waiting.aside, waiting.pending, waiting.new) == (False, True, 0)
    assert waiting.bots == (("C1", AT),)
    aside = detailed({"C1": (AT, False)})
    assert (aside.aside, aside.pending, aside.new) == (True, False, 0)
    wanted = detailed({"C1": (AT, True)})
    assert (wanted.aside, wanted.pending, wanted.new) == (False, False, 1)
    # Neither kind is listed as unresolved, or handed to Claude to address.
    pr = {**threaded(thread("T1", bot("C1")), thread("T2", bot("C2"))), "url": "u"}
    found = github.parse_detail(pr, judged={"C1": (AT, False)})
    assert found.unresolved == () and found.unjudged == (("C2", AT),)


def test_what_was_said_is_asked_for_by_id(gh):
    review = {
        "__typename": "PullRequestReviewComment",
        "id": "C1",
        "body": "This can be None.",
        "path": "src/a.py",
        "author": {"login": "greptile"},
    }
    under = {"__typename": "IssueComment", "id": "C2", "body": "## Report", "author": None}
    gh.answer = {"data": {"nodes": [review, under, None]}}
    assert github.said(["C2", "C1", "C3"]) == [
        github.Said("C1", "greptile", "This can be None.", "src/a.py"),
        github.Said("C2", "someone", "## Report"),
    ]
    assert 'nodes(ids: ["C1", "C2", "C3"])' in gh.calls[0][4]
    gh.answer = {"errors": [{"message": "Bad credentials"}]}
    with pytest.raises(GitHubError, match="Bad credentials"):
        github.said(["C1"])


def test_whats_done_with_is_only_what_github_says_is(gh):
    def on(state: str, **more) -> dict:
        return {"pullRequest": {"state": state}, **more}

    gh.answer = {
        "data": {
            "nodes": [
                on("OPEN", isResolved=False),  # a thread still open on an open pull request
                on("OPEN", isResolved=True),
                on("MERGED", isResolved=False),
                on("OPEN"),  # a comment on an open pull request
                on("CLOSED"),
                None,  # deleted
                None,  # GitHub wouldn't say, which isn't the same thing
            ]
        },
        "errors": [
            {"type": "NOT_FOUND", "path": ["nodes", 5], "message": "Could not resolve"},
            {"type": "FORBIDDEN", "path": ["nodes", 6], "message": "SAML"},
        ],
    }
    assert github.over(["a", "b", "c", "d", "e", "f", "g"]) == {"b", "c", "e", "f"}
    # Asked a hundred at a time, and nothing is done with if GitHub won't answer.
    gh.answer = {"data": {"nodes": [on("MERGED")] * 100}}
    with pytest.raises(GitHubError):
        github.over([f"id{i:03}" for i in range(150)])
    assert len(gh.calls) == 3
    gh.calls.clear()
    assert github.over([]) == set() and gh.calls == []


def test_pull_requests_that_are_closed_are_found_by_where_they_are(gh):
    gh.answer = {
        "data": {"repository": {"q7": {"state": "OPEN"}, "q8": {"state": "MERGED"}, "q9": None}},
        "errors": [{"type": "NOT_FOUND", "path": ["repository", "q9"], "message": "no"}],
    }
    addresses = [
        "https://github.com/acme/widgets/pull/7",
        "https://github.com/acme/widgets/pull/8",
        "https://github.com/acme/widgets.git#9",
        "somewhere else entirely",
    ]
    assert github.closed(addresses) == {addresses[1], addresses[2]}
    assert len(gh.calls) == 1 and "owner=acme" in gh.calls[0] and "name=widgets" in gh.calls[0]
    # A repository GitHub won't tell of has nothing closed that oo can say.
    gh.answer = {"errors": [{"message": "Could not resolve to a Repository"}]}
    assert github.closed(addresses) == set()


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
    gh.answer = {"data": {"repository": {"p0": {"nodes": [brief]}, "q7": {**MORE, "number": 7}}}}
    env = Env.from_json(raw_env("1", "sam/feat"))
    found = github.lookup([env])["1"].pr
    assert found is not None and found.checks is None and len(gh.calls) == 1
    assert "statusCheckRollup" not in " ".join(gh.calls[0])
    # The rest is asked once its number is known: which checks are required goes by that.
    found = github.lookup([env], more=True)["1"].pr
    assert found is not None and found.checks is not None
    assert "statusCheckRollup" not in " ".join(gh.calls[1])
    asked = " ".join(gh.calls[2])
    assert "q7: pullRequest(number: 7)" in asked and "isRequired(pullRequestNumber: 7)" in asked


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


class FakeRepo:
    """A repository of pull requests on GitHub, answering what oo asks of it: each is its
    number, its branch, the branch it's to merge into, and its state."""

    def __init__(self, *pulls: tuple[int, str, str, str], main: str = "main"):
        self.pulls = pulls
        self.main = main
        self.calls: list[str] = []

    def node(self, pull: tuple[int, str, str, str]) -> dict:
        n, head, base, state = pull
        url = f"https://github.com/acme/widgets/pull/{n}"
        return {"number": n, "headRefName": head, "baseRefName": base, "state": state, "url": url}

    def run(self, args, **kwargs):
        query = next(a for a in args if a.startswith("query="))
        self.calls.append(query)
        values = dict(a.split("=", 1) for a in args if "=" in a and not a.startswith("query="))
        repository: dict = {}
        for alias, field, var in re.findall(r"(\w+): pullRequests\((\w+): \$(\w+)", query):
            branch = values[var]
            if field == "headRefName":
                found = [p for p in self.pulls if p[1] == branch][-1:]
            else:
                found = [p for p in self.pulls if p[2] == branch and p[3] != "CLOSED"]
            repository[alias] = {"nodes": [self.node(p) for p in found]}
        for alias, n in re.findall(r"(\w+): pullRequest\(number: (\d+)\)", query):
            found = [p for p in self.pulls if p[0] == int(n)]
            repository[alias] = self.node(found[0]) if found else None
        if "defaultBranchRef" in query:
            repository["defaultBranchRef"] = {"name": self.main}
        return subprocess.CompletedProcess(
            args, 0, json.dumps({"data": {"repository": repository}}), ""
        )


@pytest.fixture
def repo(monkeypatch):
    def make(*pulls, main="main"):
        fake = FakeRepo(*pulls, main=main)
        monkeypatch.setattr(github.shutil, "which", lambda name: "/usr/bin/gh")
        monkeypatch.setattr(github.subprocess, "run", fake.run)
        return fake

    return make


def widgets(branch: str, env_id: str = "e0") -> Env:
    return Env.from_json(raw_env(env_id, branch, repo="https://github.com/acme/widgets"))


def numbers(status) -> list[int]:
    return [pull.number for pull in status.stack]


def test_a_branch_at_the_top_of_a_stack_finds_the_ones_under_it_bottom_first(repo):
    repo((1, "a", "main", "OPEN"), (2, "b", "a", "OPEN"), (3, "c", "b", "OPEN"))
    status = github.lookup([widgets("c")], stacked={})["e0"]
    assert status.pr is not None and status.pr.number == 3
    assert numbers(status) == [1, 2, 3] and status.indents == (0, 0, 0)
    assert status.pr in status.stack


def test_a_branch_at_the_bottom_of_a_stack_finds_the_ones_on_it(repo):
    repo(
        (1, "a", "main", "OPEN"),
        (2, "b", "a", "OPEN"),
        (3, "c", "b", "OPEN"),
        (4, "d", "c", "CLOSED"),
    )
    assert numbers(github.lookup([widgets("a")], stacked={})["e0"]) == [1, 2, 3]


def test_a_pull_request_on_its_own_has_no_stack_and_nothing_more_is_asked(repo):
    fake = repo((1, "a", "main", "OPEN"))
    status = github.lookup([widgets("a")], stacked={})["e0"]
    assert status.stack == () and len(fake.calls) == 1


def test_without_being_asked_to_stacks_arent_looked_for(repo):
    fake = repo((1, "a", "main", "OPEN"), (2, "b", "a", "OPEN"))
    assert github.lookup([widgets("b")])["e0"].stack == ()
    assert "baseRefName:" not in fake.calls[0]


def test_a_fork_comes_straight_after_where_it_forked_set_in(repo):
    repo(
        (1, "a", "main", "OPEN"),
        (2, "b", "a", "OPEN"),
        (3, "c", "b", "OPEN"),
        (4, "fork", "a", "OPEN"),
        (5, "fork2", "fork", "OPEN"),
    )
    status = github.lookup([widgets("c")], stacked={})["e0"]
    assert numbers(status) == [1, 4, 5, 2, 3]
    assert status.indents == (0, 1, 1, 0, 0)


def test_a_merged_one_stays_in_its_stack_by_what_was_seen_before(repo):
    # Once 1 merged and its branch went, GitHub had 2 merge into main instead.
    repo((1, "a", "main", "MERGED"), (2, "b", "main", "OPEN"), (3, "c", "b", "OPEN"))
    url = "https://github.com/acme/widgets/pull/%d"
    assert numbers(github.lookup([widgets("c")], stacked={})["e0"]) == [2, 3]
    status = github.lookup([widgets("c")], stacked={url % 2: url % 1})["e0"]
    assert numbers(status) == [1, 2, 3]
    assert status.stack[0].state == "merged"
    assert github.links([status]) == {url % 3: url % 2}


def test_a_stack_thats_all_merged_is_done_with(repo):
    repo((1, "a", "main", "MERGED"), (2, "b", "a", "MERGED"))
    assert github.lookup([widgets("b")], stacked={})["e0"].stack == ()


def test_instances_on_one_stack_each_have_all_of_it(repo):
    repo((1, "a", "main", "OPEN"), (2, "b", "a", "OPEN"), (3, "c", "b", "OPEN"))
    found = github.lookup([widgets("a", "e0"), widgets("c", "e1")], stacked={})
    assert numbers(found["e0"]) == numbers(found["e1"]) == [1, 2, 3]
    assert [found[e].pr for e in ("e0", "e1")] == [found["e0"].stack[0], found["e0"].stack[2]]


def hidden(repo, *branches: str, stacked: dict[int, int] | None = None, pulls=()):
    """What `without_merged` makes of environments on `branches` of a repository."""
    repo(*pulls)
    url = "https://github.com/acme/widgets/pull/%d"
    seen = {url % upper: url % lower for upper, lower in (stacked or {}).items()}
    found = github.lookup([widgets(b, b) for b in branches], stacked=seen)
    return found, github.without_merged(found, seen)


def test_hiding_what_merged_leaves_the_rest_of_the_stack(repo):
    pulls = [(1, "a", "main", "MERGED"), (2, "b", "main", "OPEN"), (3, "c", "b", "OPEN")]
    before, shown = hidden(repo, "c", stacked={2: 1}, pulls=pulls)
    assert numbers(before["c"]) == [1, 2, 3]  # which is as it was
    assert numbers(shown["c"]) == [2, 3] and shown["c"].indents == (0, 0)


def test_one_left_once_the_merged_are_hidden_is_on_no_stack(repo):
    pulls = [(1, "a", "main", "MERGED"), (2, "b", "main", "OPEN")]
    _, shown = hidden(repo, "b", stacked={2: 1}, pulls=pulls)
    assert shown["b"].stack == () and shown["b"].pr.number == 2


def test_one_merged_into_the_middle_leaves_the_rest_joined_across_it(repo):
    pulls = [(1, "a", "main", "OPEN"), (2, "b", "a", "MERGED"), (3, "c", "b", "OPEN")]
    _, shown = hidden(repo, "c", pulls=pulls)
    assert numbers(shown["c"]) == [1, 3]


def test_a_fork_at_a_merged_one_is_two_stacks_once_its_hidden(repo):
    pulls = [
        (1, "a", "main", "MERGED"),
        (2, "b", "a", "OPEN"),
        (3, "c", "b", "OPEN"),
        (4, "fork", "a", "OPEN"),
    ]
    _, shown = hidden(repo, "c", "fork", pulls=pulls)
    assert numbers(shown["c"]) == [2, 3] and shown["fork"].stack == ()
    # An open one that no environment is on would be lost by that, so they stay together.
    _, shown = hidden(repo, "c", pulls=pulls)
    assert numbers(shown["c"]) == [4, 2, 3] and shown["c"].indents == (1, 0, 0)


def test_an_environments_own_merged_one_only_stays_with_a_stack_that_needs_it(repo):
    pulls = [
        (1, "a", "main", "MERGED"),
        (2, "b", "a", "MERGED"),
        (3, "c", "b", "OPEN"),
        (4, "d", "c", "OPEN"),
    ]
    _, shown = hidden(repo, "b", "d", pulls=pulls)
    assert shown["b"].stack == () and shown["b"].pr.number == 2
    assert numbers(shown["d"]) == [3, 4]
    _, shown = hidden(repo, "b", pulls=pulls)
    assert numbers(shown["b"]) == [2, 3, 4]
