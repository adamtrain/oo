from __future__ import annotations

import shutil
import subprocess

import pytest
from conftest import raw_env

from oo import summary
from oo.changes import Changes
from oo.envs import Env
from oo.github import BranchStatus, PullRequest
from oo.summary import SummaryError

ENV = Env.from_json(raw_env("1", "sam/feat"))
CHANGES = Changes(
    commits=("1a2b3c add two",), files=(" M a.py",), stat=" a.py | 2 ++", diff="+two", cut=True
)


def test_the_prompt_lays_the_changes_out_under_the_ask():
    status = BranchStatus(pr=PullRequest(12, "open", ""))
    text = summary.prompt(ENV, CHANGES, status)
    assert text.startswith(summary.ASK)
    for part in (
        "Branch: sam/feat",
        "Pull request: #12, open",
        "Commits since main, newest first:\n1a2b3c add two",
        "Uncommitted, from git status:\n M a.py",
        "Commits not pushed yet: none",
        "Files changed:\n a.py | 2 ++",
        "The diff (cut short: the whole diff is longer):\n+two",
    ):
        assert part in text


def test_the_prompt_leaves_out_what_there_isnt_but_says_when_nothing_is_uncommitted():
    text = summary.prompt(ENV, Changes(diff="+x", unpushed=2))
    assert "Pull request" not in text and "Commits since main" not in text
    # Left unsaid, Claude has gone looking, and reported on the folder it was run in.
    assert "Uncommitted, from git status: nothing" in text
    assert "Commits not pushed yet: 2" in text
    assert text.endswith("The diff:\n+x")


@pytest.fixture
def claude(monkeypatch):
    """Fake Claude Code: a record of how it was run, and an answer to change."""
    ran: list[tuple[list[str], dict]] = []
    answer = subprocess.CompletedProcess([], 0, "It adds two.\n", "a warning\n")

    def run(args, **kwargs):
        ran.append((args, kwargs))
        return answer

    monkeypatch.setattr(shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.delenv("OO_SUMMARY_MODEL", raising=False)
    return ran, answer


def test_generate_asks_claude_code_here_with_nothing_to_act_with(claude):
    ran, _ = claude
    assert summary.generate("the prompt") == "It adds two."
    [(args, kwargs)] = ran
    assert args[:4] == ["/bin/claude", "-p", "--model", "haiku"]
    assert args[args.index("--tools") + 1] == ""
    # Its own account of itself is replaced, so that it isn't told about this machine's folders.
    assert args[args.index("--system-prompt") + 1] == summary.ROLE
    assert "--no-session-persistence" in args
    # The prompt goes down stdin, and it doesn't run in whatever repo oo was started in.
    assert kwargs["input"] == "the prompt" and "the prompt" not in args
    assert kwargs["cwd"]


def test_generate_can_be_someone_other_than_a_writer_of_summaries(claude):
    ran, _ = claude
    summary.generate("x", role="You sort comments.")
    [(args, _)] = ran
    assert args[args.index("--system-prompt") + 1] == "You sort comments."


def test_generate_takes_your_choice_of_model(claude, monkeypatch):
    ran, _ = claude
    monkeypatch.setenv("OO_SUMMARY_MODEL", "opus")
    summary.generate("x")
    assert ran[0][0][3] == "opus"


def test_generate_says_why_it_couldnt(claude, monkeypatch):
    _, answer = claude
    answer.returncode, answer.stdout, answer.stderr = 1, "", "noise\nNot logged in\n"
    with pytest.raises(SummaryError) as e:
        summary.generate("x")
    assert e.value.hint == "Not logged in"

    monkeypatch.setattr(shutil, "which", lambda name: None)
    with pytest.raises(SummaryError, match="isn't installed"):
        summary.generate("x")


def test_generate_gives_up_on_one_that_takes_too_long(claude, monkeypatch):
    def run(args, **kwargs):
        raise subprocess.TimeoutExpired(args, 1)

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(SummaryError, match="too long"):
        summary.generate("x")
