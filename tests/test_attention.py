from __future__ import annotations

from datetime import UTC, datetime, timedelta

from conftest import raw_env

from oo import attention
from oo.envs import Env
from oo.github import BranchStatus, PullRequest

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
    assert "Press s" in flag.detail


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
