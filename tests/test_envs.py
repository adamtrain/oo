from __future__ import annotations

from datetime import UTC, datetime

import pytest
from conftest import raw_env

from oo.envs import Ambiguous, Env, NoMatch, branch_prefix, by_branch, matches, pick, sort_envs


def env(*args, **kwargs) -> Env:
    return Env.from_json(raw_env(*args, **kwargs))


ENVS = [
    env("11111111-aaaa", "sam/feat-10", "running", active="2026-09-30T10:00:00Z"),
    env("22222222-bbbb", "sam/feat-10-2", "stopped", active="2026-09-29T10:00:00Z"),
    env("33333333-cccc", "sam/docs", "stopped", active="2026-09-28T10:00:00Z", name="Docs"),
    env("44444444-dddd", "kim/review-me", "stopped"),
    env("55555555-eeee", "main", "stopped"),
]


def test_parses_what_we_need():
    e = env(
        "abc", "sam/x", "running", changed=["a.py", "b.py"], active="2026-09-30T18:07:04.123456789Z"
    )
    assert (e.branch, e.phase, e.repo, e.changed_count) == ("sam/x", "running", "widgets", 2)
    assert e.changes == ("a.py", "b.py")
    assert e.last_active == datetime(2026, 9, 30, 18, 7, 4, 123456, tzinfo=UTC)


def test_falls_back_to_the_spec_before_cloning():
    e = Env.from_json(
        {
            "id": "abc",
            "spec": {
                "content": {
                    "initializer": {
                        "specs": [
                            {"git": {"cloneTarget": "sam/new", "remoteUri": "https://x/y.git"}}
                        ]
                    }
                }
            },
            "status": {"phase": "ENVIRONMENT_PHASE_CREATING"},
        }
    )
    assert (e.branch, e.repo, e.phase, e.last_active) == ("sam/new", "y", "creating", None)


def test_a_detached_head_shows_the_name_instead():
    e = env("abc", "(detached)", name="AuthFix")
    assert (e.branch, e.short_branch("sam/")) == ("", "AuthFix")


def test_a_detached_head_without_a_name_shows_the_id_not_the_clone_target():
    raw = raw_env("abc", "(detached)")
    raw["spec"]["content"] = {"initializer": {"specs": [{"git": {"cloneTarget": "main"}}]}}
    assert Env.from_json(raw).short_branch("sam/") == "abc"


def test_detached_isnt_something_to_match_on():
    assert matches([env("abc", "(detached)", name="AuthFix")], "det", "sam/") == []


def test_shows_deleting_and_stopping_as_soon_as_theyre_asked_for():
    assert env("abc", "sam/x", "running", desired="deleted").phase == "deleting"
    assert env("abc", "sam/x", "stopped", desired="deleted").phase == "deleting"
    assert env("abc", "sam/x", "deleted", desired="deleted").phase == "deleted"
    assert env("abc", "sam/x", "running", desired="stopped").phase == "stopping"
    assert env("abc", "sam/x", "starting", desired="stopped").phase == "stopping"
    assert env("abc", "sam/x", "stopped", desired="stopped").phase == "stopped"


@pytest.mark.parametrize(
    ("value", "expected"),
    [("", ""), ("sam", "sam/"), ("sam/", "sam/"), (" sam ", "sam/"), ("sam-", "sam-")],
)
def test_branch_prefix_gets_a_separator(monkeypatch, value, expected):
    monkeypatch.setenv("OO_BRANCH_PREFIX", value)
    assert branch_prefix() == expected


def test_short_branch_strips_only_your_prefix():
    assert ENVS[0].short_branch("sam/") == "feat-10"
    assert ENVS[3].short_branch("sam/") == "kim/review-me"
    assert ENVS[0].short_branch("") == "sam/feat-10"


def ids(envs: list[Env]) -> list[str]:
    return [e.id[:2] for e in envs]


@pytest.mark.parametrize(
    ("query", "prefix", "expected"),
    [
        ("feat-10", "sam/", ["11"]),  # exact with prefix beats substring feat-10-2
        ("feat-10", "", ["11"]),  # branch tail, no prefix needed
        ("sam/feat-10-2", "sam/", ["22"]),  # full branch name
        ("review-me", "sam/", ["44"]),  # someone else's prefix
        ("feat", "sam/", ["11", "22"]),  # substring
        ("DOCS", "", ["33"]),  # case-insensitive, name or branch
        ("Docs", "", ["33"]),  # exact name
        ("4444", "", ["44"]),  # ID prefix
        ("-eeee", "", ["55"]),  # ID suffix
        ("11111111-aaaa", "", ["11"]),  # full ID
        ("nope", "", []),
        ("  ", "", []),
    ],
)
def test_matches(query, prefix, expected):
    assert ids(matches(ENVS, query, prefix)) == expected


def test_pick_complains_about_different_branches():
    with pytest.raises(Ambiguous) as e:
        pick(ENVS, "feat", "sam/")
    assert ids(e.value.candidates) == ["11", "22"]


def test_pick_complains_when_nothing_matches():
    with pytest.raises(NoMatch):
        pick(ENVS, "nope", "sam/")


def test_pick_wont_guess_between_environments_on_one_branch():
    twins = [
        env("0000-aaaaaa", "sam/twin", "stopped", active="2026-09-30T11:00:00Z"),
        env("0000-bbbbbb", "sam/twin", "running", active="2026-09-30T09:00:00Z"),
    ]
    with pytest.raises(Ambiguous) as e:
        pick(twins, "twin", "sam/")
    assert [c.short_id for c in e.value.candidates] == ["bbbbbb", "aaaaaa"]  # running first
    assert pick(twins, "aaaaaa", "sam/").id == "0000-aaaaaa"


def test_sort_puts_running_first_then_recent():
    shuffled = [ENVS[2], ENVS[1], ENVS[0], env("66", "starting-one", "starting")]
    assert ids(sort_envs(shuffled)) == ["11", "66", "22", "33"]


def test_by_branch_is_a_to_z_with_numbers_as_numbers():
    envs = [
        Env.from_json(raw_env("1", "sam/fde-10", "running")),
        Env.from_json(raw_env("2", "Sam/alpha")),
        Env.from_json(raw_env("3", "sam/fde-9", "running")),
        Env.from_json(raw_env("4", "main")),
    ]
    assert [e.branch for e in by_branch(envs)] == ["main", "Sam/alpha", "sam/fde-9", "sam/fde-10"]


def test_by_branch_puts_twins_oldest_first_and_goes_by_name_without_a_branch():
    newer = Env.from_json(raw_env("b", "sam/feat", created="2026-09-02T00:00:00Z"))
    older = Env.from_json(raw_env("a", "sam/feat", created="2026-09-01T00:00:00Z"))
    unnamed = Env.from_json(raw_env("c", "(detached)", name="scratch"))
    assert [e.id for e in by_branch([newer, unnamed, older])] == ["a", "b", "c"]
    assert [e.id for e in by_branch([unnamed, Env.from_json(raw_env("d", "sam/zed"))])] == [
        "d",
        "c",
    ]


@pytest.mark.parametrize(
    ("branch", "ticket"),
    [
        ("adam/fde-390-1", "FDE-390"),
        ("FDE-12", "FDE-12"),
        ("sam/login-fix", ""),
        ("sam/v2-rewrite", ""),
        ("sam/abc-12-then-de-34", "ABC-12"),
        ("main", ""),
    ],
)
def test_the_ticket_a_branch_is_named_for(branch, ticket):
    assert Env.from_json(raw_env("1", branch)).ticket == ticket


def test_where_a_ticket_is_on_the_web(monkeypatch):
    env = Env.from_json(raw_env("1", "adam/fde-390-1"))
    assert env.ticket_url == ""
    monkeypatch.setenv("OO_TICKET_URL", "https://tickets.example/browse/{}")
    assert env.ticket_url == "https://tickets.example/browse/FDE-390"
    monkeypatch.setenv("OO_TICKET_URL", "https://tickets.example/browse")
    assert env.ticket_url == "https://tickets.example/browse/FDE-390"
    assert Env.from_json(raw_env("2", "main")).ticket_url == ""
