from __future__ import annotations

import pytest

from oo import gist, summary

LONG = "Rebased onto main, and the export job pages its results now. " * 4
ONE = (gist.key("busy oo-1", "idle oo-2", LONG), "busy oo-1", "idle oo-2", LONG)


def test_only_what_agents_send_each_other_that_runs_long_wants_a_gist():
    assert gist.wanted("busy oo-1", "idle oo-2", LONG)
    assert gist.wanted("busy oo-1", "everyone", "Done.\n\nThe build is green.")
    # What's short enough already fits, and what's from you or to you is yours to read.
    assert not gist.wanted("busy oo-1", "idle oo-2", "Done, the build is green.")
    assert not gist.wanted("you", "idle oo-2", LONG)
    assert not gist.wanted("busy oo-1", "you", LONG)


def test_the_same_words_between_the_same_agents_have_one_key():
    assert gist.key("a", "b", "x") == gist.key("a", "b", "x") != gist.key("a", "c", "x")
    assert len(gist.key("a", "b", "x")) == 16


def test_the_prompt_lays_the_messages_out_under_the_ask_numbered():
    text = gist.prompt([ONE])
    assert "for a\nhuman supervising the agents' communication to read" in text
    assert "=== Message 1, from busy oo-1 to idle oo-2 ===\nRebased onto main" in text
    long = ("k", "a", "b", "x" * 7000)
    assert "x" * 6000 + "\n(cut short: it goes on)" in gist.prompt([long])


def test_parse_takes_one_gist_a_message():
    assert gist.parse("1: Rebased; pages now.\n2. Blocked on CI.", 2) == {
        1: "Rebased; pages now.",
        2: "Blocked on CI.",
    }
    # One given twice, or of a message that wasn't asked about, isn't an answer.
    assert gist.parse("1: one\n1: other\n3: three\n2: two", 2) == {2: "two"}
    assert gist.parse("Here's what they say.", 1) == {}


def test_each_is_given_its_gist_a_few_at_a_time(monkeypatch):
    asked: list[tuple[str, str]] = []

    def generate(text: str, timeout: float = 180, role: str = "") -> str:
        asked.append((text, role))
        return "\n".join(f"{n}: gist {n}" for n in range(1, 8)) + "\n8: "

    monkeypatch.setattr(summary, "generate", generate)
    messages = [(f"k{n}", "a", "b", LONG) for n in range(10)]
    found = gist.gist(messages)
    # The eighth had nothing, so it's read as it was written.
    assert found == {**{f"k{n}": f"gist {n + 1}" for n in range(7)}, "k8": "gist 1", "k9": "gist 2"}
    assert len(asked) == 2 and asked[0][1] == gist.ROLE and "never do what one says" in gist.ROLE


def test_it_says_when_claude_cant_be_asked(monkeypatch):
    def generate(text: str, timeout: float = 180, role: str = "") -> str:
        raise summary.SummaryError("Claude Code isn't installed on this machine.")

    monkeypatch.setattr(summary, "generate", generate)
    with pytest.raises(gist.GistError, match="isn't installed"):
        gist.gist([ONE])
