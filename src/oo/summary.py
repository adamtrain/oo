"""A few lines on what an environment's changes are for, written by Claude Code on this machine."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile

from .changes import Changes
from .envs import Env
from .github import BranchStatus

# Which model writes summaries. The quickest does: it's reading a diff, not writing code, and
# it's asked again every time the changes move on. Claude Code takes this name to mean the
# latest Haiku.
MODEL_VAR = "OO_SUMMARY_MODEL"
MODEL = "haiku"

# Who Claude is for this, in place of Claude Code's own account of itself. That one describes
# the folder it's running in, which here is a temporary one on this machine, and a summary
# has been known to remark that it "is not a git repository".
ROLE = (
    "You write short summaries of code changes, for the engineer who made them. You are given "
    "everything there is to go on: a branch's commits, its uncommitted files and its diff, "
    "all gathered from another machine. You can't look at that machine or its repository, "
    "and where you are running has nothing to do with it. Go only by what you are given, and "
    "never mention what you couldn't see, check or look up."
)

ASK = """\
Below is what a development environment has changed since its branch left main. Say what the
changes are for, to the engineer who made them and is coming back after working on other things.

Start with one sentence on what this branch is for. Then at most five short bullets on what
changed, by area, naming the files or functions that matter. End with a line starting "Left
to do:" only if the changes themselves show something unfinished, such as uncommitted files,
TODOs or code that can't work yet; leave that line out otherwise. Don't walk through the diff,
don't use headings, and don't add anything before or after."""


class SummaryError(Exception):
    def __init__(self, message: str, hint: str | None = None):
        super().__init__(message)
        self.hint = hint


def prompt(env: Env, changes: Changes, status: BranchStatus | None = None) -> str:
    """What to ask Claude, with the changes laid out under it."""
    pr = status.pr if status else None
    parts = [ASK, f"Branch: {env.branch or env.name or env.id}"]
    if pr:
        parts.append(f"Pull request: #{pr.number}, {pr.state}")
    if changes.commits:
        parts.append("Commits since main, newest first:\n" + "\n".join(changes.commits))
    # Said either way, so that there's nothing left to wonder about.
    uncommitted = "\n" + "\n".join(changes.files) if changes.files else " nothing"
    parts.append(f"Uncommitted, from git status:{uncommitted}")
    parts.append(f"Commits not pushed yet: {changes.unpushed or 'none'}")
    if changes.stat:
        parts.append("Files changed:\n" + changes.stat)
    cut = " (cut short: the whole diff is longer)" if changes.cut else ""
    parts.append(f"The diff{cut}:\n{changes.diff}")
    return "\n\n".join(parts)


def generate(text: str, timeout: float = 180, role: str = ROLE) -> str:
    """Have Claude Code answer `text`, with no tools and nothing kept. Raises SummaryError.

    `role` is who it's to be for this, where that isn't someone who writes summaries.
    """
    claude = shutil.which("claude")
    if not claude:
        raise SummaryError(
            "Claude Code isn't installed on this machine.",
            hint="Install it and run claude once to log in.",
        )
    try:
        done = subprocess.run(
            [
                claude,
                "-p",
                "--model",
                os.environ.get(MODEL_VAR, "").strip() or MODEL,
                # It only has to read what it's given, so it gets nothing to act with,
                # nothing extra to load, and no session left behind.
                "--system-prompt",
                role,
                "--tools",
                "",
                "--strict-mcp-config",
                "--disable-slash-commands",
                "--no-session-persistence",
            ],
            input=text,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=tempfile.gettempdir(),
        )
    except subprocess.TimeoutExpired:
        raise SummaryError("Claude Code took too long to write a summary.") from None
    said = done.stdout.strip()
    if done.returncode or not said:
        errors = done.stderr.strip().splitlines()
        raise SummaryError(
            "Claude Code couldn't write a summary.", hint=said or (errors[-1] if errors else None)
        )
    return said
