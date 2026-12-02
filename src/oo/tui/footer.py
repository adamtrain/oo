"""The line of keys along the bottom of a screen: what you can press, where you are.

It's the one place keys are named. What's on the screen above it says how things stand,
and never which key to press about it.
"""

from __future__ import annotations

from collections.abc import Sequence

from rich.text import Text

from .. import render

GAP = "  ·  "
# A key, and a word or two on what it does. None where it doesn't apply just now.
Key = tuple[str, str] | None


def typing_to_claude() -> Text:
    """What leads the line while every key goes to Claude Code: a block of Claude's orange."""
    return Text(" Typing to Claude Code ", style=f"bold {render.ON_CLAUDE} on {render.CLAUDE}")


def line(keys: Sequence[Key], width: int = 0, lead: str | Text = "") -> Text:
    """`keys` as one line, after `lead` if there's anything to say first.

    They come most useful first. Given a `width`, the ones that don't fit are left off from
    the end, all but the last: that one is how you find the rest.
    """
    fitting = [key for key in keys if key]

    def drawn() -> Text:
        text = Text(style=f"bold {render.ACCENT}")
        text.append_text(lead) if isinstance(lead, Text) else text.append(lead)
        for i, (key, does) in enumerate(fitting):
            text.append(GAP if i or lead else "", style=render.FAINT)
            text.append(key, style="bold")
            text.append(f" {does}", style=render.FAINT)
        return text

    while width and len(fitting) > 1 and drawn().cell_len > width:
        del fitting[-2]
    return drawn()
