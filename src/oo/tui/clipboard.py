"""Putting text on your clipboard, whatever the terminal makes of it."""

from __future__ import annotations

import shutil
import subprocess

from textual.app import App

# The programs that set the clipboard: on macOS, on Wayland, and on X11.
TOOLS = (["pbcopy"], ["wl-copy"], ["xclip", "-selection", "clipboard"])


def copy(app: App, text: str) -> None:
    """Copy `text`, through the terminal and through the system's own tool if it has one.

    Terminals take a copy as an escape code, but macOS's Terminal ignores it, so both are tried.
    """
    app.copy_to_clipboard(text)
    for tool in TOOLS:
        if shutil.which(tool[0]):
            try:
                subprocess.run(tool, input=text.encode(), timeout=5, check=False)
            except (OSError, subprocess.TimeoutExpired):
                continue
            return
