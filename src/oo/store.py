"""What oo keeps on this machine between runs: your settings for `oo ui`, and your groups.

They live as JSON files in the same folder as your library, which reads only .md and .txt
files, so they stay out of its way.
"""

from __future__ import annotations

import json
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from . import prompts
from .envs import Env, by_branch

SETTINGS = "settings.json"
GROUPS = "groups.json"
SEEN = "seen.json"
IGNORED = "ignored.json"


def _read(name: str) -> dict[str, Any]:
    """What a file in oo's folder holds. One that's missing or mangled holds nothing."""
    try:
        data = json.loads((prompts.folder() / name).read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(name: str, data: dict[str, Any]) -> None:
    """Replace a file in oo's folder, all at once, making the folder if it isn't there."""
    folder = prompts.folder()
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=folder, prefix=f".{name}.", delete=False) as f:
        temp = Path(f.name)
        try:
            json.dump(data, f, indent=2)
            f.write("\n")
        except BaseException:
            f.close()
            temp.unlink(missing_ok=True)
            raise
    temp.replace(folder / name)


@dataclass(slots=True)
class Settings:
    """What you've chosen in `oo ui`'s settings."""

    # Whether oo ui keeps bk signed in on every running environment. It copies a credential
    # into them, so it's yours to turn on.
    keep_bk: bool = False
    # Whether starting something from the library takes you to it, rather than leaving you
    # where you were while it gets going.
    follow: bool = True
    # Whether a pull request with unresolved review threads counts as held up by them.
    # GitHub merges with threads open, so they're only shown unless you say otherwise.
    threads_block: bool = False

    @classmethod
    def load(cls) -> Settings:
        kept = _read(SETTINGS)
        return cls(
            keep_bk=kept.get("keep_bk") is True,
            follow=kept.get("follow") is not False,
            threads_block=kept.get("threads_block") is True,
        )

    def save(self) -> None:
        kept = {"keep_bk": self.keep_bk, "follow": self.follow}
        _write(SETTINGS, {**kept, "threads_block": self.threads_block})


def load_ignored() -> dict[str, int]:
    """The review threads you've said to ignore: how many comments each had then, by its ID.

    One with more in it since is no longer ignored.
    """
    return {
        thread: count
        for thread, count in _read(IGNORED).items()
        if isinstance(count, int) and not isinstance(count, bool)
    }


def save_ignored(ignored: dict[str, int]) -> None:
    _write(IGNORED, dict(ignored))


def load_seen() -> dict[str, datetime | None]:
    """When each environment's pull request had last changed, the last time you looked at it."""
    seen: dict[str, datetime | None] = {}
    for env_id, when in _read(SEEN).items():
        try:
            seen[env_id] = datetime.fromisoformat(when) if isinstance(when, str) else None
        except ValueError:
            seen[env_id] = None
    return seen


def save_seen(seen: dict[str, datetime | None]) -> None:
    _write(SEEN, {env_id: when.isoformat() if when else None for env_id, when in seen.items()})


@dataclass(slots=True)
class Groups:
    """Your own way of grouping environments, which Ona knows nothing about.

    An environment is in one group at most, and is remembered by its ID, so that it stays
    put when its branch changes.
    """

    names: list[str] = field(default_factory=list)  # every group, in the order they were made
    of: dict[str, str] = field(default_factory=dict)  # each grouped environment's group, by ID

    @classmethod
    def load(cls) -> Groups:
        groups = cls()
        for group in _read(GROUPS).get("groups") or []:
            name = group.get("name") if isinstance(group, dict) else None
            if isinstance(name, str) and name.strip() and name.strip() not in groups.names:
                groups.names.append(name.strip())
                for env_id in group.get("environments") or []:
                    if isinstance(env_id, str):
                        groups.of.setdefault(env_id, name.strip())
        return groups

    def save(self) -> None:
        listed = [
            {"name": name, "environments": sorted(i for i, g in self.of.items() if g == name)}
            for name in self.names
        ]
        _write(GROUPS, {"groups": listed})

    def assign(self, env_id: str, name: str | None) -> None:
        """Put an environment in a group, making the group if it's new, or in none."""
        name = (name or "").strip()
        if not name:
            self.of.pop(env_id, None)
            return
        if name not in self.names:
            self.names.append(name)
        self.of[env_id] = name

    def rename(self, old: str, new: str) -> bool:
        """Call a group something else. False if that's nothing, or another group's name."""
        new = new.strip()
        if old not in self.names or not new or (new != old and new in self.names):
            return False
        self.names[self.names.index(old)] = new
        self.of = {env_id: new if group == old else group for env_id, group in self.of.items()}
        return True

    def remove(self, name: str) -> None:
        """Forget a group. What was in it is in no group."""
        if name in self.names:
            self.names.remove(name)
        self.of = {env_id: group for env_id, group in self.of.items() if group != name}

    def forget(self, env_id: str) -> None:
        """An environment is gone for good."""
        self.of.pop(env_id, None)

    def sections(self, envs: list[Env]) -> list[tuple[str | None, list[Env]]]:
        """The list in sections: each group A to Z with what's in it, then what's in none.

        With no groups there's one section, with no name. Each is in order of branch.
        """
        if not self.names:
            return [(None, by_branch(envs))]
        ordered = sorted(self.names, key=str.lower)
        found: list[tuple[str | None, list[Env]]] = [
            (name, by_branch([e for e in envs if self.of.get(e.id) == name])) for name in ordered
        ]
        rest = by_branch([e for e in envs if self.of.get(e.id) not in self.names])
        return [*found, (None, rest)] if rest else found
