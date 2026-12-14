from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from conftest import raw_env

from oo import attention
from oo.envs import Env
from oo.github import BranchStatus, Checks, PullRequest, Reviews

NOW = datetime(2026, 9, 30, 15, 0, tzinfo=UTC)
MERGED = BranchStatus(pr=PullRequest(12, "merged", "https://github.com/acme/widgets/pull/12"))


def env(phase: str = "stopped", **kwargs) -> Env:
    return Env.from_json(raw_env("1", "sam/feat", phase, **kwargs))


def kinds(*args) -> list[str]:
    return [flag.kind for flag in attention.flags(*args, now=NOW)]


def test_nothing_to_say_about_a_tidy_stopped_environment():
    assert attention.flags(env(), BranchStatus(pushed=True), now=NOW) == []


def test_a_running_environment_nobody_has_touched_is_idle():
    [flag] = attention.flags(env("running", active="2026-09-30T12:00:00Z"), None, now=NOW)
    assert (flag.kind, flag.short) == ("idle", "idle 3h")
    assert flag.detail == "Running, with nothing happening in it for 3h."


def test_a_running_environment_in_use_isnt_idle():
    assert kinds(env("running", active="2026-09-30T14:30:00Z"), None) == []


def test_a_stopped_environment_is_never_idle():
    assert kinds(env(active="2026-09-01T12:00:00Z"), None) == []


def test_a_merged_pull_request_is_said_without_saying_what_to_do_about_it():
    [flag] = attention.flags(env(), MERGED, now=NOW)
    assert (flag.kind, flag.short) == ("merged", "merged")
    assert flag.detail == "Pull request #12 is merged."


def test_a_merged_pull_request_with_work_left_behind_says_so():
    [flag] = attention.flags(env(changed=["a.py"]), MERGED, now=NOW)
    assert flag.short == "merged, not pushed"
    assert "1 uncommitted file" in flag.detail and "safe" not in flag.detail


def test_stopped_with_work_github_doesnt_have():
    status = BranchStatus(pushed=False)
    [flag] = attention.flags(env(changed=["a.py", "b.py"]), status, now=NOW)
    assert (flag.kind, flag.short) == ("unpushed", "not pushed")
    assert "2 uncommitted files and an unpushed commit" in flag.detail


def test_running_with_uncommitted_work_is_just_work_in_progress():
    assert kinds(env("running", active="2026-09-30T14:59:00Z", changed=["a.py"]), None) == []


def test_idle_and_merged_can_both_be_true():
    assert kinds(env("running", active="2026-09-29T12:00:00Z"), MERGED) == ["idle", "merged"]


def test_span_reads_like_the_list():
    assert attention.span(timedelta(seconds=20)) == "1m"
    assert attention.span(timedelta(minutes=59)) == "59m"
    assert attention.span(timedelta(hours=47)) == "47h"
    assert attention.span(timedelta(days=3)) == "3d"


def pull(state: str = "open", **kwargs) -> PullRequest:
    return PullRequest(12, state, "", **kwargs)


def shorts(pr: PullRequest) -> list[str]:
    return [flag.short for flag in attention.review(pr)]


def test_failing_checks_want_you_unless_its_a_draft():
    failing = Checks("failing", passed=20, failed=2)
    [flag] = attention.review(pull(checks=failing))
    assert (flag.kind, flag.short) == ("ci", "CI failing")
    assert flag.detail == "2 of 22 checks on #12 failed."
    assert shorts(pull("draft", checks=failing)) == []
    assert shorts(pull(checks=Checks("running", running=3))) == []


def test_changes_asked_for_and_conflicts_each_want_you():
    asked = Reviews(changes=("alex", "sam"), threads=2)
    flags = attention.review(pull("changes requested", reviews=asked, conflicts=True))
    assert [f.short for f in flags] == ["changes asked", "conflicts"]
    assert flags[0].detail == "alex and sam asked for changes on #12."


def test_unresolved_threads_only_hold_it_up_if_you_say_they_do():
    passing, approved = Checks("passing", passed=3), Reviews(approved=("s",), threads=2)
    ready = pull("approved", checks=passing, reviews=approved)
    # GitHub merges with threads open, so they're neither flagged nor in the way.
    assert shorts(ready) == ["ready to merge"]
    [flag] = attention.review(ready, attention.BLOCK)
    assert (flag.kind, flag.short, flag.good) == ("threads", "2 threads", False)
    assert flag.detail == "2 review threads are unresolved on #12."
    [one] = attention.review(pull(reviews=Reviews(threads=1)), attention.BLOCK)
    assert one.short == "1 thread"


def test_comments_new_to_you_are_flagged_without_holding_it_up():
    passing = Checks("passing", passed=3)
    said = Reviews(approved=("s",), threads=3, new=2)
    ready = pull("approved", checks=passing, reviews=said)
    comments, merge = attention.review(ready)
    assert (comments.kind, comments.short, comments.good) == ("comments", "2 new comments", False)
    assert comments.detail == (
        "2 comments are new in review threads on #12, since you last said anything there."
    )
    assert merge.short == "ready to merge"
    [one] = attention.review(pull(reviews=Reviews(threads=1, new=1)))
    assert one.short == "1 new comment" and one.detail.startswith("1 comment is new")
    # What people have said under the pull request counts with them, and it says where.
    [under] = attention.review(pull(reviews=Reviews(under=1)))
    assert under.short == "1 new comment"
    assert under.detail == "1 comment is new under #12, since you last said anything there."
    [both] = attention.review(pull(reviews=Reviews(threads=1, new=2, under=1)))
    assert both.short == "3 new comments"
    assert both.detail == (
        "3 comments are new on #12, since you last said anything there: "
        "2 in review threads and 1 under it."
    )
    assert attention.review(pull(reviews=Reviews(under=1)), attention.COUNT) == []
    assert attention.review(pull(reviews=Reviews(under=1)), attention.BLOCK) == []
    # Threads with nothing new in them say nothing, and nor does any if they're only counted.
    assert shorts(pull(reviews=Reviews(threads=3))) == []
    assert [f.short for f in attention.review(ready, attention.COUNT)] == ["ready to merge"]
    # Blocking, it's the threads that are flagged, however many comments are new.
    assert [f.short for f in attention.review(ready, attention.BLOCK)] == ["3 threads"]


def test_a_pull_request_thats_ready_is_good_news():
    ready = pull("approved", checks=Checks("passing", passed=3), reviews=Reviews(approved=("s",)))
    [flag] = attention.review(ready)
    assert (flag.kind, flag.short, flag.good) == ("ready", "ready to merge", True)


def test_one_github_is_to_merge_itself_isnt_said_to_be_ready():
    passing, approved = Checks("passing", passed=3), Reviews(approved=("s",))
    ready = pull("approved", checks=passing, reviews=approved, automerge=True)
    assert shorts(ready) == []
    # What holds it up is still said.
    failing = pull(checks=Checks("failing", failed=1, passed=2), automerge=True)
    assert shorts(failing) == ["CI failing"]
    # Nor is one with the box ticked for a merge queue that isn't GitHub's. Until it's
    # ticked it is, even if GitHub was told to merge it before there was a box.
    assert shorts(replace(ready, automerge=False, box="IC_1", ticked=True)) == []
    assert shorts(replace(ready, box="IC_1")) == ["ready to merge"]


def test_in_the_merge_queue_a_pull_request_wants_nothing_of_you():
    failing, asked = Checks("failing", failed=1), Reviews(changes=("s",), threads=2, new=2)
    queued = pull("approved", checks=failing, reviews=asked, conflicts=True, queued=3, queue=22)
    assert attention.review(queued, attention.BLOCK) == []
    assert attention.review(queued) == []
    # Nor in a queue that isn't GitHub's, which has no place for it, only a word.
    boxed = replace(queued, queued=None, queue=0, box="IC_1", ticked=True, stage="testing")
    assert attention.review(boxed, attention.BLOCK) == []
    assert [flag.short for flag in attention.review(replace(boxed, stage="waiting"))] != []


def test_an_approval_gone_stale_isnt_flagged_or_called_ready():
    passing = Checks("passing", passed=3)
    assert shorts(pull("stale approval", checks=passing, reviews=Reviews(stale=("sam",)))) == []


def test_a_pull_request_thats_done_with_wants_nothing_more():
    failing = Checks("failing", failed=1)
    assert shorts(pull("merged", checks=failing, conflicts=True)) == []
    assert shorts(pull("closed", checks=failing)) == []


def test_the_pull_requests_flags_come_after_the_environments_own():
    failing = BranchStatus(pr=pull(checks=Checks("failing", failed=1, passed=1)), pushed=True)
    idle = env("running", active="2026-09-30T12:00:00Z")
    assert kinds(idle, failing) == ["idle", "ci"]


def test_one_stacked_on_another_isnt_ready_until_all_below_it_is():
    passing, approved = Checks("passing", passed=3), Reviews(approved=("s",))

    def layer(number: int, branch: str, onto: str, state: str = "approved", **kwargs):
        url = f"https://github.com/acme/widgets/pull/{number}"
        return PullRequest(
            number,
            state,
            url,
            checks=passing,
            reviews=approved,
            branch=branch,
            onto=onto,
            **kwargs,
        )

    bottom = layer(10, "sam/one", "main", "open")
    middle = layer(11, "sam/two", "sam/one")
    top = layer(12, "sam/three", "sam/two")
    status = BranchStatus(pr=top, stack=(bottom, middle, top), indents=(0, 0, 0))
    assert status.below(top) == (middle, bottom)
    # The bottom one isn't approved, so neither above it is ready, though both are themselves.
    assert status.holding(top) == (bottom,) and status.holding(middle) == (bottom,)
    assert not status.ready(top) and top.ready
    assert kinds(env(), status) == []
    assert attention.review(middle, held=status.holding(middle)) == []
    # Nor while what's below is approved but its checks fail, or it has conflicts.
    failing = replace(bottom, state="approved", checks=Checks("failing", failed=1, passed=2))
    status = replace(status, stack=(failing, middle, top))
    assert status.holding(top) == (failing,) and kinds(env(), status) == []
    conflicted = replace(bottom, state="approved", conflicts=True)
    assert not replace(status, stack=(conflicted, middle, top)).ready(top)
    # Once what's below is ready, merged or in the merge queue, so is what's on it.
    for clear in (
        replace(bottom, state="approved"),
        replace(bottom, state="merged"),
        replace(bottom, state="approved", queued=1, queue=2),
    ):
        status = replace(status, stack=(clear, middle, top))
        assert status.holding(top) == () and status.ready(top)
        assert kinds(env(), status) == ["ready"]
    # What's above it doesn't hold it back.
    status = replace(status, pr=middle, stack=(clear, middle, replace(top, state="open")))
    assert status.ready(middle) and kinds(env(), status) == ["ready"]
