from __future__ import annotations

import io
import json
import shlex
import subprocess

import pytest

from oo import headless, ssh
from oo.headless import Event


def line(**data) -> str:
    return json.dumps(data) + "\n"


# What every turn runs: Claude Code talking JSON both ways, with oo to ask for say-so.
CLAUDE = (
    "claude -p --input-format stream-json --output-format stream-json --verbose "
    "--permission-prompt-tool stdio --permission-mode auto "
    f"--settings {shlex.quote(headless.SETTINGS)}"
)

INIT = line(type="system", subtype="init", session_id="s-1", model="claude-fable-5-2")
TOOL = line(
    type="assistant",
    session_id="s-1",
    message={
        "content": [
            {"type": "text", "text": " Looking. "},
            {"type": "tool_use", "name": "Bash", "input": {"command": "git status\ngit log"}},
        ]
    },
)
RESULT = line(
    type="result",
    subtype="success",
    is_error=False,
    session_id="s-1",
    result="All done.",
    total_cost_usd=0.0423,
    duration_ms=12400,
    permission_denials=[{"tool_name": "Edit", "tool_input": {"file_path": "a.py"}}],
)


def test_command_runs_one_headless_turn_in_the_repo(monkeypatch):
    monkeypatch.delenv("OO_CLAUDE_ARGS", raising=False)
    outer = shlex.split(headless.command("/workspaces/my repo"))
    assert outer[:2] == ["bash", "-lc"]
    script = outer[2]
    assert script.startswith("cd '/workspaces/my repo' || exit 1; ")
    assert script.endswith(f"exec {CLAUDE}")
    assert "command -v claude" in script


def test_command_resumes_a_session_and_takes_your_arguments(monkeypatch):
    monkeypatch.setenv("OO_CLAUDE_ARGS", "--permission-mode acceptEdits --model 'my model'")
    script = shlex.split(headless.command(resume="s-1"))[2]
    assert not script.startswith("cd ")
    assert script.endswith(
        f"{CLAUDE} --resume s-1 --permission-mode acceptEdits --model 'my model'"
    )
    assert shlex.split(headless.command(extra=[]))[2].endswith(CLAUDE)


def test_events_from_the_start_of_a_turn():
    assert headless.events(INIT) == [Event("started", text="claude-fable-5-2", session="s-1")]


def test_events_from_what_claude_says_and_does():
    assert headless.events(TOOL) == [
        Event("said", text="Looking.", session="s-1"),
        Event("tool", text="git status", name="Bash", session="s-1"),
    ]


def test_events_from_the_end_of_a_turn_include_what_was_turned_down():
    assert headless.events(RESULT) == [
        Event("denied", text="a.py", name="Edit"),
        Event("done", text="All done.", session="s-1", cost=0.0423, seconds=12.4),
    ]


def test_a_turn_that_ends_in_an_error_failed():
    [event] = headless.events(line(type="result", is_error=True, result="Not logged in"))
    assert (event.kind, event.text) == ("failed", "Not logged in")


@pytest.mark.parametrize(
    "noise",
    [
        "not json\n",
        "[]\n",
        line(type="system", subtype="hook_started"),
        line(type="user", message={"content": [{"type": "tool_result", "content": "hi"}]}),
        line(type="assistant", message={"content": "odd"}),
    ],
)
def test_lines_oo_has_no_use_for_say_nothing(noise):
    assert headless.events(noise) == []


class StaysOpen(io.StringIO):
    """A stdin the test can still read once it's been closed."""

    def close(self) -> None:
        pass


class FakeProcess:
    """Stands in for ssh: takes the prompt, and prints whatever the test says claude printed."""

    def __init__(self, output: str, code: int = 0):
        self.stdin = StaysOpen()
        self.stdout = io.StringIO(output)
        self.code = code
        self.terminated = False

    def wait(self):
        return self.code

    def poll(self):
        return self.code

    def terminate(self):
        self.terminated = True


def sent(process: FakeProcess) -> list[dict]:
    """Each line oo wrote to Claude Code's stdin."""
    return [json.loads(written) for written in process.stdin.getvalue().splitlines()]


@pytest.fixture
def run(monkeypatch):
    """Fake ssh, recording each command and answering with the next canned process."""
    ran: list[list[str]] = []
    answers: list[FakeProcess] = []

    def popen(args, **kwargs):
        ran.append(args)
        return answers.pop(0)

    monkeypatch.setattr(ssh, "binary", lambda name: f"/bin/{name}")
    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.delenv("OO_CLAUDE_ARGS", raising=False)
    return ran, answers


def test_a_session_sends_the_prompt_on_stdin_and_resumes_on_the_next_turn(run):
    ran, answers = run
    first, second = FakeProcess(INIT + TOOL + RESULT), FakeProcess(INIT + RESULT)
    answers += [first, second]
    session = headless.Session("env-1", "/workspaces/widgets")

    kinds = [event.kind for event in session.send("Fix the build")]
    assert kinds == ["started", "said", "tool", "denied", "done"]
    assert sent(first) == [
        {"type": "user", "message": {"role": "user", "content": "Fix the build"}}
    ]
    assert session.id == "s-1"
    assert ran[0][:4] == ["/bin/ssh", "-o", "BatchMode=yes", "env-1.ona.environment"]
    assert "--resume" not in ran[0][4]
    # The prompt never goes on a command line.
    assert "Fix the build" not in " ".join(ran[0])

    list(session.send("And the tests?"))
    assert "--resume s-1" in ran[1][4]


def test_a_turn_that_dies_says_what_the_shell_said(run):
    _, answers = run
    answers.append(FakeProcess("Claude Code isn't installed there.\n", code=127))
    [event] = headless.Session("env-1").send("hi")
    assert event == Event("failed", text="Claude Code isn't installed there.")


def test_a_turn_that_dies_silently_still_ends(run):
    _, answers = run
    answers.append(FakeProcess(INIT, code=255))
    events = list(headless.Session("env-1").send("hi"))
    assert events[-1] == Event("failed", text="It exited with 255 before finishing.")


ASK = line(
    type="control_request",
    request_id="r-1",
    request={
        "subtype": "can_use_tool",
        "tool_name": "Bash",
        "input": {"command": "git push origin HEAD"},
        "tool_use_id": "t-1",
        "permission_suggestions": [
            {"type": "addDirectories", "directories": ["/x"], "destination": "session"},
            {
                "type": "addRules",
                "rules": [{"toolName": "Bash", "ruleContent": "git push:*"}],
                "behavior": "allow",
                "destination": "localSettings",
            },
            {"type": "setMode", "mode": "acceptEdits", "destination": "session"},
        ],
    },
)
QUESTION = line(
    type="control_request",
    request_id="r-2",
    request={
        "subtype": "can_use_tool",
        "tool_name": "AskUserQuestion",
        "tool_use_id": "t-2",
        "input": {
            "questions": [
                {
                    "question": "Which colour?",
                    "header": "Colour",
                    "multiSelect": False,
                    "options": [{"label": "Red", "description": "warm"}, {"label": "Blue"}],
                }
            ]
        },
    },
)


def test_a_request_to_use_a_tool_is_something_to_ask_you():
    [event] = headless.events(ASK)
    assert (event.kind, event.name, event.text, event.request) == (
        "ask", "Bash", "git push origin HEAD", "r-1",
    )  # fmt: skip
    assert event.data["input"] == {"command": "git push origin HEAD"}
    assert event.data["always"] == ('[["Bash", "git push:*"]]', "Bash(git push:*)")


def test_what_would_stop_it_asking_again():
    edits = [{"type": "setMode", "mode": "acceptEdits", "destination": "session"}]
    assert headless.standing(edits) == ("acceptEdits", "edits to files")
    whole_tool = [{"type": "addRules", "behavior": "allow", "rules": [{"toolName": "WebFetch"}]}]
    assert headless.standing(whole_tool) == ('[["WebFetch", ""]]', "WebFetch")
    for nothing in (None, [], "odd", [{"type": "addDirectories"}], [{"type": "setMode"}]):
        assert headless.standing(nothing) is None


def test_a_question_from_claude_comes_with_its_choices():
    [event] = headless.events(QUESTION)
    assert (event.kind, event.request) == ("question", "r-2")
    assert event.data["input"]["questions"][0]["options"][1] == {"label": "Blue"}


def test_requests_oo_has_no_answer_for_and_ones_taken_back():
    odd = line(type="control_request", request_id="r-3", request={"subtype": "mcp_message"})
    assert headless.events(odd) == [Event("unhandled", text="mcp_message", request="r-3")]
    taken_back = line(type="control_cancel_request", request_id="r-1")
    assert headless.events(taken_back) == [Event("withdrawn", request="r-1")]


def test_a_session_answers_what_it_was_asked_down_stdin(run):
    _, answers = run
    process = FakeProcess(INIT + ASK + QUESTION + RESULT)
    answers.append(process)
    session = headless.Session("env-1")
    for event in session.send("Push it"):
        if event.kind == "ask":
            session.allow(event)
        elif event.kind == "question":
            session.reply(event, {"Which colour?": "Blue"})
    _, allowed, replied = sent(process)
    assert allowed == {
        "type": "control_response",
        "response": {
            "request_id": "r-1",
            "subtype": "success",
            "response": {"behavior": "allow", "updatedInput": {"command": "git push origin HEAD"}},
        },
    }
    asked = replied["response"]["response"]["updatedInput"]
    assert replied["response"]["request_id"] == "r-2"
    assert asked["answers"] == {"Which colour?": "Blue"} and len(asked["questions"]) == 1


def test_what_you_said_no_to_isnt_reported_back_as_news(run):
    _, answers = run
    denials = [
        {"tool_name": "Bash", "tool_use_id": "t-1", "tool_input": {"command": "git push"}},
        {"tool_name": "Edit", "tool_use_id": "t-9", "tool_input": {"file_path": "a.py"}},
    ]
    result = line(type="result", is_error=False, result="ok", permission_denials=denials)
    process = FakeProcess(INIT + ASK + result)
    answers.append(process)
    session = headless.Session("env-1")
    seen = []
    for event in session.send("Push it"):
        seen.append(event)
        if event.kind == "ask":
            session.deny(event)
    assert sent(process)[1]["response"]["response"] == {
        "behavior": "deny",
        "message": "The user said no.",
    }
    # The one Claude Code's settings turned down by themselves is still worth saying.
    assert [(e.name, e.text) for e in seen if e.kind == "denied"] == [("Edit", "a.py")]


def test_a_request_oo_cant_answer_is_told_so_rather_than_left_waiting(run):
    _, answers = run
    odd = line(type="control_request", request_id="r-3", request={"subtype": "mcp_message"})
    process = FakeProcess(INIT + odd + RESULT)
    answers.append(process)
    kinds = [event.kind for event in headless.Session("env-1").send("hi")]
    assert "unhandled" not in kinds
    assert sent(process)[1]["response"] == {
        "request_id": "r-3",
        "subtype": "error",
        "error": "oo doesn't handle mcp_message requests.",
    }
