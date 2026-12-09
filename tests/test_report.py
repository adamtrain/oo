from __future__ import annotations

from datetime import UTC, datetime

from conftest import raw_env

from oo import report
from oo.envs import Env
from oo.github import BranchStatus, Checks, PullRequest, Reviews
from oo.tmux import Kept


def test_an_environment_says_what_the_list_says_in_names_that_stay_put():
    env = Env.from_json(raw_env("id-1", "sam/fde-390-1", changed=["a.py", "b.py"]))
    pr = PullRequest(
        number=42,
        state="open",
        url="https://github.com/acme/widgets/pull/42",
        title="Round totals",
        checks=Checks(state="failing", passed=3, failed=1),
        reviews=Reviews(approved=("alex",), threads=2, new=1, under=1),
        conflicts=True,
    )
    said = report.environment(env, BranchStatus(pr=pr, pushed=False), "Billing")
    assert said == {
        "id": "id-1",
        "name": "",
        "branch": "sam/fde-390-1",
        "repo": "widgets",
        "phase": "stopped",
        "group": "Billing",
        "ticket": "FDE-390",
        "last_active": "2026-09-30T12:00:00+00:00",
        "created": "2026-09-01T00:00:00+00:00",
        "uncommitted": 2,
        "pushed": False,
        "pull_request": {
            "number": 42,
            "state": "open",
            "url": "https://github.com/acme/widgets/pull/42",
            "title": "Round totals",
            "conflicts": True,
            "queued": None,
            "automerge": False,
            "ready": False,
            "checks": {"state": "failing", "passed": 3, "failed": 1, "running": 0},
            "reviews": {
                "approved": ["alex"],
                "stale": [],
                "changes": [],
                "unresolved_threads": 2,
                "new_comments": 2,
            },
        },
        "attention": said["attention"],
    }
    assert "not pushed" in said["attention"] and "conflicts" in said["attention"]


def test_an_environment_github_wasnt_asked_about_says_so_with_nothing():
    said = report.environment(Env.from_json(raw_env("id-1", "main", "running")), None)
    assert (said["pushed"], said["pull_request"], said["group"]) == (None, None, None)


def test_a_session_says_what_its_doing_and_which_conversation_its_in():
    env = Env.from_json(raw_env("id-1", "sam/fix", "running"))
    kept = Kept("oo-2", "Self-review", datetime(2026, 12, 8, 9, tzinfo=UTC), "waiting", "abc-2")
    assert report.session(env, kept) == {
        "environment": "id-1",
        "branch": "sam/fix",
        "session": "oo-2",
        "label": "Self-review",
        "state": "waiting",
        "needs": None,
        "conversation": "abc-2",
        "started": "2026-12-08T09:00:00+00:00",
    }
    bare = report.session(env, Kept("oo-3", "Claude 3"))
    assert (bare["state"], bare["conversation"], bare["started"]) == (None, None, None)
    # One that has yet to begin says what a person has to do in it first, where that's known.
    assert report.session(env, Kept("oo-3", "Claude 3"), "sign-in")["needs"] == "sign-in"
