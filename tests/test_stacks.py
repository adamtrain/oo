from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest
from fake_stacks import DROPPED, SERVER, SLOW, URL, FakeStacks

from oo import github, stacks
from oo.github import GitHubError
from oo.stacks import Parted, Refused, Stack

REPO = ("acme", "widgets")


@pytest.fixture
def hub(monkeypatch) -> FakeStacks:
    """A stack of three, 50, with the bottom one merged and the next now going into main."""
    fake = FakeStacks(
        (1, "a", "main", "MERGED"),
        (2, "b", "main", "OPEN"),
        (3, "c", "b", "OPEN"),
        stacks={50: [1, 2, 3]},
    )
    monkeypatch.setattr(github.shutil, "which", lambda name: "/usr/bin/gh")
    monkeypatch.setattr(github.subprocess, "run", fake.run)
    monkeypatch.setattr(stacks, "PAUSE", 0)
    return fake


def the_stack(n: int = 2) -> Stack:
    stack = stacks.look(REPO, [n])[n][1]
    assert stack is not None
    return stack


class Notes:
    """What's noted as to be put back together, now and in all."""

    def __init__(self) -> None:
        self.now: Parted | None = None
        self.ever: list[Parted | None] = []

    def __call__(self, parted: Parted | None) -> None:
        self.now = parted
        self.ever.append(parted)


def test_a_stack_is_read_bottom_first_with_what_has_merged_told_apart(hub):
    found = stacks.look(REPO, [2, 3])
    assert found[2][1] == found[3][1]
    stack = the_stack()
    assert (stack.number, stack.onto, stack.whole) == (50, "main", True)
    assert [p.number for p in stack.merged] == [1]
    assert [p.number for p in stack.rest] == [2, 3]
    assert stack.rest[0].url == URL % 2 and stack.due()


def test_a_pull_request_in_no_stack_says_so(hub):
    hub.stacks.clear()
    assert stacks.look(REPO, [2])[2][1] is None
    assert stacks.look(REPO, []) == {}


@pytest.mark.parametrize(
    "n, change",
    [
        (1, {"state": "OPEN"}),  # nothing has merged
        (3, {"state": "CLOSED"}),
        (3, {"mine": False}),
        (3, {"going": True}),
        (2, {"onto": "a"}),  # GitHub hasn't had it merge into main yet
        (3, {"onto": "main"}),  # it's not on the one below it, so they'd not stack again
    ],
)
def test_a_stack_is_left_alone_unless_the_rest_could_be_stacked_again(hub, n, change):
    hub.pulls[n].update(change)
    assert not the_stack(3).due()


def test_a_stack_is_left_alone_while_another_merge_queue_has_one_or_not_all_is_seen(hub):
    assert not the_stack().due(busy={URL % 3})
    assert not replace(the_stack(), whole=False).due()


def test_what_merged_comes_out_and_the_rest_are_stacked_again(hub):
    note = Notes()
    assert stacks.part(the_stack(), note) == stacks.TOGETHER
    assert hub.done == [("unstack", ()), ("create", (2, 3))]
    assert hub.stacks == {50: [1], 101: [2, 3]}
    # It was noted before anything was done, and dropped once it was.
    assert [n and n.pulls for n in note.ever] == [(2, 3), None]


def test_with_one_left_theres_nothing_to_stack_again(hub):
    hub.stacks[50] = [1, 2]
    note = Notes()
    assert stacks.part(the_stack(), note) == stacks.TOGETHER
    assert hub.done == [("unstack", ())] and hub.stacks == {50: [1]}
    assert note.ever == []


def test_github_turning_it_down_leaves_everything_as_it_was(hub):
    hub.fail["unstack"] = ["Unstacking not allowed"]
    note = Notes()
    with pytest.raises(Refused, match="not allowed"):
        stacks.part(the_stack(), note)
    assert hub.stacks == {50: [1, 2, 3]} and note.now is None


@pytest.mark.parametrize("how", [SERVER, SLOW, "Something odd"])
def test_stacking_them_again_is_tried_again_at_once(hub, how):
    hub.fail["create"] = [how, how]
    note = Notes()
    assert stacks.part(the_stack(), note) == stacks.TOGETHER
    assert hub.stacks == {50: [1], 101: [2, 3]} and note.now is None


def test_a_stack_made_with_the_answer_lost_isnt_made_twice(hub):
    hub.fail["create"] = [DROPPED]
    assert stacks.part(the_stack(), Notes()) == stacks.TOGETHER
    assert [step for step, _ in hub.done] == ["unstack", "create"]
    assert hub.stacks == {50: [1], 101: [2, 3]}


def test_what_cant_be_stacked_again_stays_noted_and_is_put_right_later(hub):
    hub.fail["create"] = [SERVER] * stacks.TRIES
    note = Notes()
    with pytest.raises(GitHubError, match="502"):
        stacks.part(the_stack(), note)
    assert hub.stacks == {50: [1]}
    assert note.now is not None and note.now.pulls == (2, 3)
    assert stacks.put_back(note.now) == stacks.TOGETHER
    assert hub.stacks == {50: [1], 101: [2, 3]}


@pytest.mark.parametrize("how, ended", [(SLOW, stacks.AS_WAS), (DROPPED, stacks.TOGETHER)])
def test_not_knowing_whether_it_was_unstacked_waits_until_thats_settled(hub, how, ended):
    hub.fail["unstack"] = [how]
    note = Notes()
    with pytest.raises(GitHubError):
        stacks.part(the_stack(), note)
    assert note.now is not None and [step for step, _ in hub.done] == ["unstack"]
    assert stacks.put_back(note.now) == ended
    assert (hub.home(2), hub.home(3)) == ((50, 50) if how == SLOW else (101, 101))


def test_one_github_kept_where_it_was_has_the_rest_put_back_on_it(hub):
    # 2 was set to merge itself after the stack was last looked at.
    stack, note = the_stack(), Notes()
    hub.pulls[2]["going"] = True
    with pytest.raises(GitHubError, match="left #2 in the stack"):
        stacks.part(stack, note)
    assert hub.stacks == {50: [1, 2]} and note.now is not None
    assert stacks.put_back(note.now) == stacks.AS_WAS
    assert hub.done[-1] == ("add", (3,)) and hub.stacks == {50: [1, 2, 3]}


def test_what_has_changed_since_is_allowed_for(hub):
    parted = Parted(REPO, 50, (2, 3), datetime.now(UTC))
    # Somebody has stacked them already.
    hub.stacks = {50: [1], 77: [2, 3]}
    assert stacks.put_back(parted) == stacks.TOGETHER
    # Or stacked one of them with something else.
    hub.stacks = {50: [1], 77: [3]}
    assert stacks.put_back(parted) == stacks.MOOT
    # Or there's only one left to stack.
    hub.stacks = {50: [1]}
    hub.pulls[2]["state"] = "MERGED"
    assert stacks.put_back(parted) == stacks.MOOT
    assert hub.done == []
    # Or they can't be, being on different branches now.
    hub.pulls[2]["state"], hub.pulls[3]["onto"] = "OPEN", "main"
    with pytest.raises(Refused, match="branch of the one before"):
        stacks.put_back(parted)
