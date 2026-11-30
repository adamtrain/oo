"""Links you can click: anything oo shows that has an address opens it."""

from __future__ import annotations

import re

from rich.style import Style
from rich.text import Text

URL = re.compile(r"https?://[^\s<>\"'`)\]]+")
# What can end a sentence, and so isn't part of an address that comes last in one.
TRAILING = ".,;:!?"


def to(url: str, look: str = "") -> Style:
    """The look of text that opens `url` when it's clicked.

    A click goes to oo, which opens it. The address also goes out to the terminal as a
    link of its own, for the ones that open those themselves.
    """
    return Style.parse(look) + Style(link=url, meta={"@click": f"app.visit({url!r})"})


def linked(text: str, look: str = "") -> Text:
    """`text` with every address in it underlined, and opened by a click."""
    found = Text(text, style=look)
    for match in URL.finditer(text):
        url = match[0].rstrip(TRAILING)
        found.stylize(to(url, "underline"), match.start(), match.start() + len(url))
    return found
