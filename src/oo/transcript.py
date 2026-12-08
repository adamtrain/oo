"""What Claude last said in a session, read from the conversation Claude Code keeps of it.

A session in an environment is a terminal, and all oo sees of it is its screen. Claude Code
keeps each conversation as a file of its own there, a line of JSON for everything said and
done in it, named for the conversation's ID, which a session's hooks tell oo. So what was
said is read from the end of that file.

Claude Code doesn't document the file, so this goes by what it writes: a line whose `type`
is `assistant` holds a message of Claude's, whose `content` is blocks of text, of thinking
and of tools used. A subagent's lines say `isSidechain`, and aren't the session's own.
"""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Iterable

from . import ssh

# How much of the end of a conversation's file is read, in bytes. What Claude said last is
# near the end, and a long conversation's file runs to many megabytes.
TAIL = 1_000_000
# What a conversation's ID looks like. It goes into a shell, so nothing else is taken for one.
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
# Where Claude Code keeps conversations, in a folder for each place it's been run from.
KEPT = '"$HOME"/.claude/projects'


def reading_script(session: str, most: int = TAIL) -> str:
    """The shell that prints the end of the file Claude Code keeps on the conversation with
    the ID `session`. One it can't find prints nothing."""
    if not ID.fullmatch(session):
        raise ValueError(f"{session!r} isn't a conversation's ID.")
    script = (
        f"f=$(ls {KEPT}/*/{session}.jsonl 2>/dev/null | head -n 1); "
        f'[ -n "$f" ] || exit 0; tail -c {most} "$f"'
    )
    return f"sh -c {shlex.quote(script)}"


def _text(entry: object) -> str:
    """What Claude said in one line of a conversation's file, if it's a message of the
    session's own Claude with any text in it."""
    if not isinstance(entry, dict) or entry.get("type") != "assistant" or entry.get("isSidechain"):
        return ""
    message = entry.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return content.strip()
    blocks = content if isinstance(content, list) else []
    texts = (
        block["text"]
        for block in blocks
        if isinstance(block, dict)
        and block.get("type") == "text"
        and isinstance(block.get("text"), str)
    )
    return "\n\n".join(text.strip() for text in texts if text.strip())


def last(lines: Iterable[str]) -> str:
    """What Claude last said, going by the lines of a conversation's file, or nothing.

    A line that isn't JSON is passed over: the first of a file's end is usually cut short.
    """
    said = ""
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        said = _text(entry) or said
    return said


def said(env_id: str, session: str, timeout: float = 60) -> str:
    """What Claude last said in the conversation with the ID `session`, in an environment.

    Nothing if it hasn't said anything yet, or Claude Code has no such conversation there.
    """
    found = ssh.capture(
        env_id,
        reading_script(session),
        failed="Couldn't read the conversation in the environment.",
        timeout=timeout,
    )
    return last(found.splitlines())
