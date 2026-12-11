"""How long since each kind of sync last worked, once one hasn't: Ona's list, GitHub's pull
requests, or Zippy's line.

A sync that fails is behind. So is one whose turn comes round while the last is still going,
which is skipped: what's on the screen is no newer for it. Each is behind until it next
works, and says till then how long it's been since it last did, or since oo opened if it
never has.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from rich.text import Text

from .. import render, zippy

ONA, GITHUB, ZIPPY = "Ona", "GitHub", zippy.NAME


@dataclass
class Syncs:
    opened: float = field(default_factory=time.monotonic)
    worked: dict[str, float] = field(default_factory=dict)  # when each last worked
    behind: dict[str, None] = field(default_factory=dict)  # those that haven't since, in order

    def ok(self, kind: str, now: float | None = None) -> None:
        """`kind` has just worked."""
        self.worked[kind] = time.monotonic() if now is None else now
        self.behind.pop(kind, None)

    def missed(self, kind: str) -> None:
        """`kind` has just failed, or its turn was skipped."""
        self.behind.setdefault(kind, None)

    def since(self, kind: str, now: float | None = None) -> float:
        """Seconds since `kind` last worked, or since oo opened if it never has."""
        now = time.monotonic() if now is None else now
        return now - self.worked.get(kind, self.opened)

    def said(self, now: float | None = None) -> list[Text]:
        """What each that's behind says, like `GitHub synced 2m 05s ago`, in amber."""
        return [
            Text(
                f"{kind} synced {render.duration(self.since(kind, now))} ago"
                if kind in self.worked
                else f"{kind} not synced in {render.duration(self.since(kind, now))}",
                style=render.AMBER,
            )
            for kind in self.behind
        ]
