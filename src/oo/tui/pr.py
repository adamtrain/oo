"""How a pull request reads in oo: a few words in the list, and its threads in the details."""

from __future__ import annotations

import re
from datetime import datetime

from rich.console import Group, RenderableType
from rich.padding import Padding
from rich.text import Text

from .. import render
from ..github import STALE, Detail, PullRequest, Remark
from . import links

# How many lines of what started a thread to show before it's opened, and how long each can be.
LINES, WIDTH = 6, 160
# How far in what was said sits, under who said it, and how far in each reply's author does.
SAID, REPLY = (0, 0, 0, 4), (0, 0, 0, 2)


def number(pr: PullRequest) -> Text:
    """Its number, linked, and its state if that's anything other than open: draft, merged
    or closed. The number is blue while GitHub is to merge it itself, once it can."""
    look = render.BLUE if pr.open and pr.automerge else ""
    cell = Text(f"#{pr.number}", style=links.to(pr.url, look) if pr.url else look)
    if pr.state in ("draft", "merged", "closed"):
        cell.append(f" {pr.state}", style=render.PR_LOOKS.get(pr.state, render.FAINT))
    return cell


def queued(place: int, of: int = 0) -> str:
    """Where it is in the merge queue, like `queued 3 of 22`."""
    return f"queued {place} of {of}" if of >= place else f"queued {place}"


def checks(pr: PullRequest, manual: bool = False) -> Text:
    """How the checks its merge waits on stand: `✕ 2` with how many have failed, `» running`
    or `✓`.

    One in the merge queue says where it is in that instead, like `queued 3`: its checks
    are the queue's business by then. How long the queue is goes for every pull request in
    it, so that's said once, by the list, and not here.

    `manual` is one you've left out of the updates oo makes to branches itself, which is
    said after, like `✕ 2 · no auto-update`: if its checks fail, having them run again is
    up to you.
    """
    found = pr.checks
    if pr.open and pr.queued is not None:
        return Text(queued(pr.queued), style=render.BLUE)
    if not pr.open:
        return Text("")
    if found is None or not found.total:
        cell = Text("")
    elif found.state == "failing":
        cell = Text(f"✕ {found.failed}", style=render.ERROR)
    elif found.state == "running":
        cell = Text("» running", style=render.AMBER)
    else:
        cell = Text("✓", style=render.GREEN)
    if manual:
        cell.append(" · " if cell.plain else "", style=render.FAINT)
        cell.append("no auto-update", style=render.FAINT)
    return cell


def reviews(pr: PullRequest, threads_block: bool = False) -> Text:
    """Where its reviews have got to: `changes: sam`, `approved`, `stale approval`, `in review`
    or `2 commented`. In the merge queue it's `queued`, and that's all: its reviews are done
    with, and so are its threads.

    It's how things stand, not a tally, and nobody is counted who's still to answer. It's
    `approved` once an approval of the work as it is leaves GitHub wanting no more review
    before it merges. Short of that, as when it wants a code owner's or a second one, it's
    still `in review`. An approval from before work was last pushed is a `stale approval`,
    never an approval. Someone who asked for changes and has since been asked to review
    again is one more still to answer: `changes` names only those whose request stands.
    Unresolved threads are counted quietly, unless `threads_block` says they hold it up.
    """
    found = pr.reviews
    if pr.open and pr.queued is not None:
        return Text("queued", style=render.BLUE)
    if not pr.open or found is None:
        return Text("")
    if found.changes:
        cell = Text(f"changes: {', '.join(found.changes)}", style=render.AMBER)
    elif found.approved and not found.short:
        cell = Text("approved", style=render.GREEN)
    elif found.stale and not found.approved:
        cell = Text(STALE, style=render.AMBER)
    elif found.waiting or found.approved:
        cell = Text("in review", style=render.FAINT)
    elif found.commented:
        cell = Text(f"{len(found.commented)} commented", style=render.FAINT)
    else:
        cell = Text("")
    if found.threads:
        cell.append(" · " if cell.plain else "", style=render.FAINT)
        cell.append(f"{found.threads} open", style=render.AMBER if threads_block else render.FAINT)
    return cell


def standing(pr: PullRequest) -> str:
    """How it stands, in a word or two: like `open ✕` with how its checks came out, or
    `queued 3 of 22` in the merge queue."""
    if pr.open and pr.queued is not None:
        return queued(pr.queued, pr.queue)
    marks = {"failing": " ✕", "running": " »", "passing": " ✓"}
    return pr.state + (marks.get(pr.checks.state, "") if pr.checks and pr.open else "")


def _by(remark: Remark, now: datetime) -> Text:
    """Who said it, when, and for a thread where, how many have replied, and how many of
    its comments are new to you."""
    replies = f"{remark.replies} repl{'y' if remark.replies == 1 else 'ies'}"
    about = [
        (remark.author, "bold"),
        (render.ago(remark.when, now) if remark.when else "", render.FAINT),
        (remark.where, render.FAINT),
        (replies if remark.replies else "", render.FAINT),
        (f"{remark.new} new" if remark.new else "", render.AMBER),
    ]
    head = Text()
    for i, (part, look) in enumerate(part for part in about if part[0]):
        head.append(" · " if i else "", style=render.FAINT)
        head.append(part, style=look)
    return head


def _start(body: str) -> Text:
    """The first few lines of what someone wrote, each cut short if it runs long."""
    written = [line.rstrip() for line in body.strip().splitlines() if line.strip()]
    lines = [
        links.linked(f"{line[:WIDTH]}{'…' if len(line) > WIDTH else ''}")
        for line in written[:LINES]
    ]
    if len(written) > LINES:
        lines.append(Text(f"and {len(written) - LINES} more lines", style=render.FAINT))
    return Text("\n").join(lines)


def _whole(body: str) -> Text:
    """All of what someone wrote, with the gaps between its paragraphs kept to a line."""
    return links.linked(re.sub(r"\n\s*\n", "\n\n", body.strip()))


def thread(remark: Remark, now: datetime, full: bool = False) -> RenderableType:
    """A review thread: who started it, when and where, then the start of what they wrote.

    In `full` it's all of what they wrote, and everything said in reply.
    """
    head = Text("▾ " if full else "▸ ", style=render.FAINT).append_text(_by(remark, now))
    if not full:
        if remark.bot:
            # What programs write runs long, so it's only there once the thread is opened.
            return head.append("  (written by a bot)", style=render.FAINT)
        return Group(head, Padding(_start(remark.body), SAID)) if remark.body.strip() else head
    parts: list[RenderableType] = [head, Padding(_whole(remark.body), SAID)]
    for reply in remark.follows:
        parts += [Text(""), Padding(_by(reply, now), REPLY), Padding(_whole(reply.body), SAID)]
    if (unread := remark.replies - len(remark.follows)) > 0:
        more = f"and {unread} more repl{'y' if unread == 1 else 'ies'}, on GitHub"
        parts += [Text(""), Padding(Text(more, style=render.FAINT), REPLY)]
    return Group(*parts)


def address(detail: Detail) -> str:
    """A prompt asking Claude to deal with the unresolved review threads, if there are any.

    The ones you've ignored are left out of it.
    """
    threads = detail.unresolved
    if not threads:
        return ""
    listed = "\n\n".join(
        f"- {thread.where or 'general'} ({thread.author}):\n  "
        + thread.body.strip().replace("\n", "\n  ")
        for thread in threads
    )
    return (
        f"Pull request #{detail.number} ({detail.url}) has {len(threads)} unresolved review "
        f"thread{'' if len(threads) == 1 else 's'}. For each one, make the change it asks "
        "for, or tell me why you wouldn't. Read the code around each before changing it. "
        "Don't push, and don't reply on GitHub: tell me what you did for each, so that I "
        f"can.\n\n{listed}"
    )


def fix(detail: Detail) -> str:
    """A prompt asking Claude to get the failing checks passing.

    Nothing if none have failed, or if it's in the merge queue, where they aren't yours to fix.
    """
    failed = [check for check in detail.checks if check.state == "failed"]
    if not failed or detail.queued is not None:
        return ""
    listed = "\n".join(
        f"- {check.name}" + (f": {check.url}" if check.url else "") for check in failed
    )
    return (
        f"These checks failed on pull request #{detail.number} ({detail.url}):\n\n{listed}\n\n"
        "Find out why each failed, from its logs, with gh or bk as it calls for. Fix what's "
        "wrong in the code, and run what you can here to check. Don't push: tell me what you "
        "found and what you changed."
    )
