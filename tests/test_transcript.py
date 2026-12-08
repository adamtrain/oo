from __future__ import annotations

import json
import shlex

import pytest

from oo import ssh, transcript


def line(kind: str, *blocks: dict, side: bool = False) -> str:
    return json.dumps({"type": kind, "isSidechain": side, "message": {"content": list(blocks)}})


def text(said: str) -> dict:
    return {"type": "text", "text": said}


def test_what_claude_last_said_is_the_last_text_of_its_own():
    lines = [
        '"cut short at the start","message":{}}',
        line("user", text("Fix the build.")),
        line("assistant", {"type": "thinking", "thinking": "Hm."}),
        line("assistant", text("Looking into it.")),
        line("assistant", {"type": "tool_use", "name": "Bash", "input": {}}),
        line("user", {"type": "tool_result", "content": "ok"}),
        line("assistant", text("Fixed: the lockfile was stale."), text("Pushed as abc123.")),
        # A subagent's lines aren't the session's own, and nor is what isn't a message.
        line("assistant", text("I am a subagent."), side=True),
        json.dumps({"type": "last-prompt"}),
        json.dumps(["not", "an", "entry"]),
    ]
    assert transcript.last(lines) == "Fixed: the lockfile was stale.\n\nPushed as abc123."


def test_a_conversation_with_nothing_said_yet_has_nothing_last():
    assert transcript.last([]) == ""
    assert transcript.last([line("user", text("Hello?")), line("assistant", text("  "))]) == ""


def test_what_was_said_as_plain_text_counts_too():
    said = json.dumps({"type": "assistant", "message": {"content": " Done. "}})
    assert transcript.last([said]) == "Done."


def test_reading_takes_the_end_of_the_conversations_file():
    command = shlex.split(transcript.reading_script("abc-123", most=500))
    assert command[:2] == ["sh", "-c"]
    assert command[2] == (
        'f=$(ls "$HOME"/.claude/projects/*/abc-123.jsonl 2>/dev/null | head -n 1); '
        '[ -n "$f" ] || exit 0; tail -c 500 "$f"'
    )


@pytest.mark.parametrize("session", ["", "abc; rm -rf ~", "../etc/passwd", "$(id)", "a b"])
def test_only_a_conversations_id_goes_into_the_shell(session):
    with pytest.raises(ValueError):
        transcript.reading_script(session)


def test_what_was_said_is_read_from_the_environment(monkeypatch):
    asked = []

    def capture(env_id, command, **_):
        asked.append((env_id, command))
        return line("assistant", text("All green.")) + "\n"

    monkeypatch.setattr(ssh, "capture", capture)
    assert transcript.said("env-1", "abc-123") == "All green."
    assert asked == [("env-1", transcript.reading_script("abc-123"))]
