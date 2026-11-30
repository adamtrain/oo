"""Your prompt library: a folder of .md and .txt files, some with blanks to fill in each time."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from .envs import Env
from .github import BranchStatus

PROMPTS_VAR = "OO_PROMPTS"
SUFFIXES = (".md", ".txt")

# A blank to fill in: {{name}}, or {{name=what it starts as}}. Names are plain words, so the
# likes of ${{ github.ref }} are left alone.
BLANK = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_-]*)\s*(?:=\s*([^{}]*?)\s*)?\}\}")
# A file can open with a few `key: value` lines between two lines of dashes.
FRONT_MATTER = re.compile(r"\A---[ \t]*\n(.*?)\n---[ \t]*(?:\n|\Z)", re.DOTALL)
HEADING = re.compile(r"^#\s+(.+?)\s*#*\s*$", re.MULTILINE)


def folder() -> Path:
    """Where your prompts live: $OO_PROMPTS, or else oo's folder among your data files."""
    if chosen := os.environ.get(PROMPTS_VAR, "").strip():
        return Path(chosen).expanduser()
    data = os.environ.get("XDG_DATA_HOME", "").strip()
    return (Path(data).expanduser() if data else Path.home() / ".local" / "share") / "oo"


@dataclass(frozen=True, slots=True)
class Blank:
    name: str
    default: str = ""


@dataclass(frozen=True, slots=True)
class Prompt:
    name: str  # its path in the library without the suffix, e.g. `review/pr`
    title: str
    description: str
    body: str
    path: Path

    @property
    def blanks(self) -> list[Blank]:
        """Each blank in the body once, in the order they come up.

        The first one to give a blank something to start as decides it for all of them.
        """
        found: dict[str, str] = {}
        for match in BLANK.finditer(self.body):
            name, default = match[1], match[2] or ""
            if name not in found or (default and not found[name]):
                found[name] = default
        return [Blank(name, default) for name, default in found.items()]

    def fill(self, values: dict[str, str]) -> str:
        """The body with its blanks filled in from `values`, or with what they start as."""
        defaults = {blank.name: blank.default for blank in self.blanks}
        return BLANK.sub(lambda m: values.get(m[1]) or defaults[m[1]], self.body)


def parse(text: str, name: str, path: Path) -> Prompt:
    """A prompt from a file's text. Its title is `title:` up top, its first heading, or its name."""
    settings: dict[str, str] = {}
    if front := FRONT_MATTER.match(text):
        for line in front[1].splitlines():
            key, colon, value = line.partition(":")
            if colon and key.strip():
                settings[key.strip().lower()] = value.strip().strip("\"'")
        text = text[front.end() :]
    body = text.strip()
    heading = HEADING.search(body) if path.suffix == ".md" else None
    title = settings.get("title") or (heading[1] if heading else "") or name
    return Prompt(
        name=name,
        title=title,
        description=settings.get("description", ""),
        body=body,
        path=path,
    )


def library(root: Path | None = None) -> list[Prompt]:
    """Every prompt under `root`, by name. Hidden, empty and unreadable files are left out."""
    root = root or folder()
    found = []
    if not root.is_dir():
        return found
    for path in root.rglob("*"):
        inside = path.relative_to(root)
        if path.suffix not in SUFFIXES or any(part.startswith(".") for part in inside.parts):
            continue
        try:
            text = path.read_text()
        except (OSError, UnicodeDecodeError):
            continue
        prompt = parse(text, inside.with_suffix("").as_posix(), path)
        if prompt.body:
            found.append(prompt)
    return sorted(found, key=lambda p: p.name.lower())


def about(env: Env, status: BranchStatus | None) -> dict[str, str]:
    """What oo can fill in by itself for an environment, by the blank's name."""
    pr = status.pr if status else None
    return {
        "branch": env.branch,
        "repo": env.repo,
        "env": env.name or env.branch or env.id,
        "pr": f"#{pr.number}" if pr else "",
        "pr_url": pr.url if pr else "",
    }
