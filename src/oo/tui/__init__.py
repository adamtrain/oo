"""`oo ui`: your environments in a full-screen list that keeps itself up to date."""

from __future__ import annotations

from .app import OoApp


def run() -> None:
    OoApp().run()
