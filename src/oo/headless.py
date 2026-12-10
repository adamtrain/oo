"""Claude Code run by oo itself in an environment: headless, over ssh, for oo to show.

Each turn is one `claude -p` on the box that talks JSON both ways. The prompt goes in on its
stdin, and a line comes back for everything Claude says and does. When Claude Code wants your
say-so to use a tool, or Claude has a question for you, that comes back as a line too, and
the answer goes in on stdin. Later turns `--resume` the session the first one started. That's
all of Claude Code's own harness, with oo as the screen.

Claude Code doesn't document the lines it exchanges with whatever is hosting it, so this goes
by what it does: `control_request` out, `control_response` in. It's what its own SDKs speak.
"""

from __future__ import annotations

import contextlib
import json
import os
import shlex
import subprocess
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from . import ssh

# Extra arguments for `claude` in the environment, e.g. `--permission-mode acceptEdits`.
ARGS_VAR = "OO_CLAUDE_ARGS"
NOT_INSTALLED = "Claude Code isn't installed there."
# How every `claude` oo runs decides what it may do without asking you: Claude Code's auto
# mode, which lets through what's safe and asks about the rest. It goes before every other
# argument, so that a mode in $OO_CLAUDE_ARGS, your settings or a prompt's own arguments is
# the one that counts.
MODE = ("--permission-mode", "auto")
# What every `claude` oo runs may do with git without Claude Code judging each one first:
# stage, commit and push, whatever the branch and however it's pushed. Committing and
# pushing is how its work gets to you, and a session nobody has open can't be told to go
# ahead. Staging is with them because the three are so often one command, and a command of
# several parts is only let through when every part is.
GIT = ("add", "commit", "push")
ALLOWED = tuple(f"Bash(git {command}:*)" for command in GIT)
# The same as settings for a `claude` that's given no others, as it takes them on its
# command line.
SETTINGS = json.dumps({"permissions": {"allow": list(ALLOWED)}}, separators=(",", ":"))
# The tool Claude asks you things with. Its questions come to oo the way requests to use any
# other tool do, and the answers go back inside what the tool was asked.
QUESTIONS = "AskUserQuestion"


@dataclass(frozen=True, slots=True)
class Event:
    """One thing that happened in a turn.

    `kind` is `started` (with the model in `text`), `said`, `tool` (its name in `name`, what it
    was asked in `text`), `denied` (a tool Claude wasn't allowed), `done` or `failed`.

    Two kinds wait on you, and say which request they are in `request`. `ask` is Claude Code
    wanting your say-so to use the tool in `name`: `data` has what the tool was asked, as
    `input`, and under `always` the rule that would stop it asking about the likes of this
    again, if there is one. `question` is Claude asking you something: `data` has its
    `input`, whose `questions` each come with `options`. `withdrawn` means the request in
    `request` no longer wants an answer.
    """

    kind: str
    text: str = ""
    name: str = ""
    session: str = ""
    cost: float | None = None
    seconds: float | None = None
    request: str = ""
    data: Any = None


def extra_args() -> list[str]:
    """What $OO_CLAUDE_ARGS adds to every `claude` oo runs."""
    return shlex.split(os.environ.get(ARGS_VAR, ""))


def command(checkout: str = "", *, resume: str = "", extra: list[str] | None = None) -> str:
    """The shell that runs one turn of Claude Code in an environment, prompt on its stdin.

    It goes through a login bash, so that `claude` is on the PATH as it is in your shell there.
    """
    claude = ["claude", "-p", "--input-format", "stream-json", "--output-format", "stream-json"]
    # --verbose is what makes it say each thing as it happens. The last sends anything that
    # needs your say-so to whatever is on its stdin and stdout, which is oo.
    claude += ["--verbose", "--permission-prompt-tool", "stdio", *MODE, "--settings", SETTINGS]
    if resume:
        claude += ["--resume", resume]
    claude += extra_args() if extra is None else extra
    script = (
        (f"cd {shlex.quote(checkout)} || exit 1; " if checkout else "")
        + 'PATH="$HOME/.local/bin:$PATH"; '
        + f"command -v claude >/dev/null || {{ echo {shlex.quote(NOT_INSTALLED)} >&2; "
        + "exit 127; }; "
        + f"exec {shlex.join(claude)}"
    )
    return f"bash -lc {shlex.quote(script)}"


def _brief(asked: Any) -> str:
    """What a tool was asked to do, in a line: its command, path or pattern, or else all of it."""
    if isinstance(asked, dict):
        for key in ("command", "file_path", "path", "pattern", "url", "query", "description"):
            if isinstance(asked.get(key), str) and asked[key].strip():
                return asked[key].strip().splitlines()[0]
        return json.dumps(asked) if asked else ""
    return str(asked or "")


def standing(suggestions: Any) -> tuple[str, str] | None:
    """The rule Claude Code suggests so that it needn't ask about the likes of a request again.

    Returns something to remember the rule by, and how to put it to you, like
    `Bash(git push:*)`. None if it suggests nothing oo can hold it to.
    """
    for suggestion in suggestions if isinstance(suggestions, list) else []:
        if not isinstance(suggestion, dict):
            continue
        if suggestion.get("type") == "addRules" and suggestion.get("behavior") == "allow":
            rules = [
                (rule.get("toolName") or "", rule.get("ruleContent") or "")
                for rule in suggestion.get("rules") or []
                if isinstance(rule, dict)
            ]
            if rules:
                said = ", ".join(f"{tool}({what})" if what else tool for tool, what in rules)
                return json.dumps(rules), said
        if suggestion.get("type") == "setMode" and suggestion.get("mode") == "acceptEdits":
            return "acceptEdits", "edits to files"
    return None


def events(line: str) -> list[Event]:
    """What a line of Claude Code's stream-json says happened: nothing, for most of them."""
    try:
        data = json.loads(line)
    except ValueError:
        return []
    if not isinstance(data, dict):
        return []
    kind, session = data.get("type"), data.get("session_id") or ""
    if kind == "system" and data.get("subtype") == "init":
        return [Event("started", text=data.get("model") or "", session=session)]
    if kind == "assistant":
        content = (data.get("message") or {}).get("content")
        found = []
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and (block.get("text") or "").strip():
                found.append(Event("said", text=block["text"].strip(), session=session))
            elif block.get("type") == "tool_use":
                found.append(
                    Event(
                        "tool",
                        text=_brief(block.get("input")),
                        name=block.get("name") or "",
                        session=session,
                    )
                )
        return found
    if kind == "control_request":
        asked = data.get("request") if isinstance(data.get("request"), dict) else {}
        request = str(data.get("request_id") or "")
        if asked.get("subtype") != "can_use_tool":
            return [Event("unhandled", text=str(asked.get("subtype") or ""), request=request)]
        given = asked.get("input") if isinstance(asked.get("input"), dict) else {}
        about = {"input": given, "tool_use_id": asked.get("tool_use_id") or ""}
        if asked.get("tool_name") == QUESTIONS:
            return [Event("question", request=request, data=about)]
        about["always"] = standing(asked.get("permission_suggestions"))
        return [
            Event(
                "ask",
                text=_brief(given),
                name=asked.get("tool_name") or "",
                request=request,
                data=about,
            )
        ]
    if kind == "control_cancel_request":
        return [Event("withdrawn", request=str(data.get("request_id") or ""))]
    if kind == "result":
        found = [
            Event(
                "denied",
                text=_brief(d.get("tool_input")),
                name=d.get("tool_name") or "",
                request=d.get("tool_use_id") or "",
            )
            for d in data.get("permission_denials") or []
            if isinstance(d, dict)
        ]
        milliseconds = data.get("duration_ms")
        found.append(
            Event(
                "failed" if data.get("is_error") else "done",
                text=str(data.get("result") or ""),
                session=session,
                cost=data.get("total_cost_usd"),
                seconds=milliseconds / 1000 if isinstance(milliseconds, (int, float)) else None,
            )
        )
        return found
    return []


class Session:
    """A conversation with Claude Code in one environment, a turn at a time."""

    def __init__(self, env_id: str, checkout: str = "", extra: list[str] | None = None):
        self.env_id = env_id
        self.checkout = checkout
        self.extra = extra
        self.id = ""  # Claude Code's own name for the session, once the first turn has started
        self._process: subprocess.Popen[str] | None = None
        self._writing = threading.Lock()
        self._refused: set[str] = set()  # the uses of tools you said no to yourself

    def send(self, prompt: str) -> Iterator[Event]:
        """Run a turn, yielding what happens as it does. Always ends with `done` or `failed`.

        An `ask` or `question` among them waits for `allow`, `deny` or `reply`, from any
        thread, while this carries on yielding. Raises ssh.SshError if ssh isn't there to run
        it with.
        """
        process = subprocess.Popen(
            [
                ssh.binary("ssh"),
                "-o",
                "BatchMode=yes",
                ssh.host(self.env_id),
                command(self.checkout, resume=self.id, extra=self.extra),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self._process = process
        assert process.stdout
        ended = False
        other: list[str] = []  # what wasn't stream-json: ssh's own complaints, or the shell's
        try:
            self._write({"type": "user", "message": {"role": "user", "content": prompt}})
            for line in process.stdout:
                found = events(line)
                if not found and line.strip() and not line.lstrip().startswith("{"):
                    other.append(line.strip())
                for event in found:
                    if event.kind == "unhandled":
                        # Something oo has no answer to. Saying so beats leaving it waiting.
                        self._answer(event, error=f"oo doesn't handle {event.text} requests.")
                        continue
                    if event.kind == "denied" and event.request in self._refused:
                        continue  # you know: it was you
                    self.id = event.session or self.id
                    if event.kind in ("done", "failed"):
                        ended = True
                        self._hang_up()  # which is what lets it exit
                    yield event
            code = process.wait()
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            self._process = None
        if not ended:
            said = other[-1] if other else f"It exited with {code} before finishing."
            yield Event("failed", text="Stopped." if code < 0 else said)

    def _write(self, message: dict[str, Any]) -> None:
        """Send Claude Code a line. One that can't be sent says why when its output ends."""
        process = self._process
        with self._writing:
            if process is None or process.stdin is None or process.stdin.closed:
                return
            try:
                process.stdin.write(json.dumps(message) + "\n")
                process.stdin.flush()
            except (OSError, ValueError):
                pass

    def _hang_up(self) -> None:
        process = self._process
        with self._writing:
            if process is not None and process.stdin is not None and not process.stdin.closed:
                with contextlib.suppress(OSError):
                    process.stdin.close()

    def _answer(
        self, event: Event, response: dict[str, Any] | None = None, error: str = ""
    ) -> None:
        answer: dict[str, Any] = {"request_id": event.request}
        if error:
            answer |= {"subtype": "error", "error": error}
        else:
            answer |= {"subtype": "success", "response": response}
        self._write({"type": "control_response", "response": answer})

    def allow(self, event: Event) -> None:
        """Let Claude use the tool an `ask` was about, as it asked to."""
        self._answer(event, {"behavior": "allow", "updatedInput": event.data["input"]})

    def deny(self, event: Event, why: str = "The user said no.") -> None:
        """Turn down an `ask`, or leave a `question` unanswered. Claude is told `why`."""
        self._refused.add(event.data.get("tool_use_id") or "")
        self._answer(event, {"behavior": "deny", "message": why})

    def reply(self, event: Event, answers: dict[str, str]) -> None:
        """Answer a `question`: what you chose for each thing it asked, by the question's text."""
        asked = {**event.data["input"], "answers": answers}
        self._answer(event, {"behavior": "allow", "updatedInput": asked})

    def stop(self) -> None:
        """Cut the turn that's running short, if one is."""
        if self._process and self._process.poll() is None:
            self._process.terminate()
