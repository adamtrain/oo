from __future__ import annotations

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


def test_a_merged_pull_request_makes_it_safe_to_delete():
    [flag] = attention.flags(env(), MERGED, now=NOW)
    assert (flag.kind, flag.short) == ("merged", "merged")
    assert "#12" in flag.detail and "safe to delete" in flag.detail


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
    [flag] = attention.review(ready, threads_block=True)
    assert (flag.kind, flag.short, flag.good) == ("threads", "2 threads", False)
    assert flag.detail == "2 review threads are unresolved on #12."
    [one] = attention.review(pull(reviews=Reviews(threads=1)), threads_block=True)
    assert one.short == "1 thread"


def test_a_pull_request_thats_ready_is_good_news():
    ready = pull("approved", checks=Checks("passing", passed=3), reviews=Reviews(approved=("s",)))
    [flag] = attention.review(ready)
    assert (flag.kind, flag.short, flag.good) == ("ready", "ready to merge", True)


def test_in_the_merge_queue_its_place_is_all_there_is_to_say():
    failing, approved = Checks("failing", failed=1), Reviews(approved=("s",))
    queued = pull("approved", checks=failing, reviews=approved, queued=3, queue=22)
    [flag] = attention.review(queued)
    assert (flag.kind, flag.short, flag.good) == ("queued", "in merge queue", True)
    assert flag.detail == "#12 is in the merge queue: 3 of 22."


def test_an_approval_from_before_the_latest_work_wants_you():
    [flag] = attention.review(pull("stale approval", reviews=Reviews(stale=("sam",))))
    assert (flag.kind, flag.short, flag.good) == ("stale", "stale approval", False)
    assert flag.detail.startswith("sam approved #12 before its latest work was pushed")
    # Someone has approved it as it stands, so the older one doesn't matter.
    assert shorts(pull("approved", reviews=Reviews(approved=("kim",), stale=("sam",)))) == []


def test_a_pull_request_thats_done_with_wants_nothing_more():
    failing = Checks("failing", failed=1)
    assert shorts(pull("merged", checks=failing, conflicts=True)) == []
    assert shorts(pull("closed", checks=failing)) == []


def test_the_pull_requests_flags_come_after_the_environments_own():
    failing = BranchStatus(pr=pull(checks=Checks("failing", failed=1, passed=1)), pushed=True)
    idle = env("running", active="2026-09-30T12:00:00Z")
    assert kinds(idle, failing) == ["idle", "ci"]
