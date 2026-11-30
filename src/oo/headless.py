"""Claude Code run by oo itself in an environment: headless, over ssh, for oo to show.

Each turn is one `claude -p --output-format stream-json` on the box, with the prompt on its
stdin, and a line of JSON back for everything Claude says and does. Later turns `--resume` the
session the first one started. That's all of Claude Code's own harness, with oo as the screen.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from . import ssh

# Extra arguments for `claude` in the environment, e.g. `--permission-mode acceptEdits`.
ARGS_VAR = "OO_CLAUDE_ARGS"
NOT_INSTALLED = "Claude Code isn't installed there."


@dataclass(frozen=True, slots=True)
class Event:
    """One thing that happened in a turn.

    `kind` is `started` (with the model in `text`), `said`, `tool` (its name in `name`, what it
    was asked in `text`), `denied` (a tool Claude wasn't allowed), `done` or `failed`.
    """

    kind: str
    text: str = ""
    name: str = ""
    session: str = ""
    cost: float | None = None
    seconds: float | None = None


def extra_args() -> list[str]:
    """What $OO_CLAUDE_ARGS adds to every `claude` oo runs."""
    return shlex.split(os.environ.get(ARGS_VAR, ""))


def command(checkout: str = "", *, resume: str = "", extra: list[str] | None = None) -> str:
    """The shell that runs one turn of Claude Code in an environment, prompt on its stdin.

    It goes through a login bash, so that `claude` is on the PATH as it is in your shell there.
    """
    claude = ["claude", "-p", "--output-format", "stream-json", "--verbose"]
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
    if kind == "result":
        found = [
            Event("denied", text=_brief(d.get("tool_input")), name=d.get("tool_name") or "")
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

    def send(self, prompt: str) -> Iterator[Event]:
        """Run a turn, yielding what happens as it does. Always ends with `done` or `failed`.

        Raises ssh.SshError if ssh isn't there to run it with.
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
        assert process.stdin and process.stdout
        ended = False
        other: list[str] = []  # what wasn't stream-json: ssh's own complaints, or the shell's
        try:
            try:
                process.stdin.write(prompt)
                process.stdin.close()
            except OSError:
                pass  # it died before reading the prompt, and says why below
            for line in process.stdout:
                found = events(line)
                if not found and line.strip() and not line.lstrip().startswith("{"):
                    other.append(line.strip())
                for event in found:
                    self.id = event.session or self.id
                    ended = ended or event.kind in ("done", "failed")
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

    def stop(self) -> None:
        """Cut the turn that's running short, if one is."""
        if self._process and self._process.poll() is None:
            self._process.terminate()
