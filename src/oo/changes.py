"""What an environment has changed since it branched from main, asked of git there over ssh."""

from __future__ import annotations

import hashlib
import shlex
from dataclasses import dataclass

from . import ssh

BASE = "main"
# The most diff to bring back, in bytes: plenty to summarize from, short of a flood.
MAX_DIFF = 60_000
# What starts each part of what the script prints, followed by the part's name.
MARK = "@@oo "


@dataclass(frozen=True, slots=True)
class Changes:
    base: str = ""  # the commit it branched from main at, if git could tell
    commits: tuple[str, ...] = ()  # its own commits, a line each, newest first
    files: tuple[str, ...] = ()  # what's uncommitted, as `git status --porcelain` lists it
    stat: str = ""  # which files changed and by how much, committed or not
    diff: str = ""
    cut: bool = False  # whether the diff was too long to bring back whole
    # How many of its commits no branch on the remote has, as far as the environment knows.
    unpushed: int = 0

    @property
    def local(self) -> str:
        """What's here that the remote doesn't have, e.g. `2 commits to push`, or nothing."""
        parts = []
        if self.unpushed:
            parts.append(f"{self.unpushed} commit{'' if self.unpushed == 1 else 's'} to push")
        if self.files:
            count = len(self.files)
            parts.append(f"{count} uncommitted file{'' if count == 1 else 's'}")
        return " and ".join(parts)

    @property
    def empty(self) -> bool:
        return not (self.commits or self.files or self.diff.strip())

    @property
    def fingerprint(self) -> str:
        """Changes that are the same have the same one, to tell when a summary is out of date."""
        text = "\n".join((*self.commits, "", *self.files, "", self.diff))
        return hashlib.sha1(text.encode()).hexdigest()[:12]


def script(checkout: str, base: str = BASE) -> str:
    """The shell that reports on the repo in `checkout`, a marked part at a time.

    It compares with where the branch left `base`, going by the environment's own idea of
    origin's, rather than fetching: this only reads. Without that to go by, it reports just
    what's uncommitted.
    """
    b = shlex.quote(base)
    body = (
        f"cd {shlex.quote(checkout)} || exit 1; "
        f"base=$(git merge-base origin/{b} HEAD 2>/dev/null "
        f"|| git merge-base {b} HEAD 2>/dev/null); "
        f'echo "{MARK}base $base"; '
        f'echo "{MARK}commits"; '
        '[ -n "$base" ] && git log --oneline --no-decorate "$base"..HEAD | head -50; '
        f'echo "{MARK}files"; git status --porcelain | head -100; '
        # Its commits that aren't on any of the remote's branches, as last fetched or pushed.
        f'echo "{MARK}unpushed"; git rev-list --count HEAD --not --remotes 2>/dev/null; '
        f'echo "{MARK}stat"; git diff --stat=100 "${{base:-HEAD}}" | tail -60; '
        f'echo "{MARK}diff"; git diff "${{base:-HEAD}}" | head -c {MAX_DIFF + 1}'
    )
    return f"sh -c {shlex.quote(body)}"


def parse(output: str) -> Changes:
    """What `script` printed, taken apart."""
    parts: dict[str, list[str]] = {}
    base, part = "", None
    lines = output.splitlines()
    for i, line in enumerate(lines):
        if part != "diff" and line.startswith(MARK):
            part, _, rest = line.removeprefix(MARK).partition(" ")
            parts[part] = []
            if part == "base":
                base = rest.strip()
            if part == "diff":
                # Everything from here on is the diff, whatever it looks like.
                parts[part] = lines[i + 1 :]
                break
        elif part:
            parts[part].append(line)
    diff = "\n".join(parts.get("diff", []))
    counted = "".join(parts.get("unpushed", [])).strip()
    cut = len(diff.encode()) > MAX_DIFF
    if cut:
        diff = diff.encode()[:MAX_DIFF].decode(errors="ignore")
    return Changes(
        base=base,
        commits=tuple(line for line in parts.get("commits", []) if line.strip()),
        files=tuple(line for line in parts.get("files", []) if line.strip()),
        stat="\n".join(parts.get("stat", [])).rstrip(),
        diff=diff,
        cut=cut,
        unpushed=int(counted) if counted.isdigit() else 0,
    )


def fetch(env_id: str, checkout: str, timeout: float = 60) -> Changes:
    """Ask git in the environment what's changed. Raises ssh.SshError if it can't be asked."""
    if not checkout:
        raise ssh.SshError("Ona hasn't said where the environment's repo is.")
    return parse(
        ssh.capture(
            env_id, script(checkout), failed="Couldn't ask git what's changed.", timeout=timeout
        )
    )
