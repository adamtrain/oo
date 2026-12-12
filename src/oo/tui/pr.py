"""How a pull request reads in oo: a few words in the list, and its threads in the details."""

from __future__ import annotations

import re
from datetime import datetime

from rich.console import Group, RenderableType
from rich.padding import Padding
from rich.text import Text

from .. import render, zippy
from ..github import STALE, PullRequest, Remark
from . import links

# How many lines of what started a thread to show before it's opened, and how long each can be.
LINES, WIDTH = 6, 160
# How far in what was said sits, under who said it, and how far in each reply's author does.
SAID, REPLY = (0, 0, 0, 4), (0, 0, 0, 2)


def number(pr: PullRequest) -> Text:
    """Its number, linked, and its state if that's anything other than open: draft, merged
    or closed. The number is blue while GitHub is to merge it itself, once it can, and while
    it's in the merge queue, and purple once it's merged."""
    look = render.BLUE if pr.merging else render.PURPLE if pr.state == "merged" else ""
    cell = Text(f"#{pr.number}", style=links.to(pr.url, look) if pr.url else look)
    if pr.state in ("draft", "merged", "closed"):
        cell.append(f" {pr.state}", style=render.PR_LOOKS.get(pr.state, render.FAINT))
    return cell


def queued(place: int, of: int = 0, word: str = "queued") -> str:
    """Where it is in the merge queue, like `queued 3 of 22`. `word` is the queue's own for
    where it's got to, if it has one."""
    return f"{word} {place} of {of}" if of >= place else f"{word} {place}"


def place(pr: PullRequest, of: bool = False) -> str:
    """Where one in the merge queue is in it, like `queued 3`, or with `of`, `queued 3 of 22`.
    A queue that isn't GitHub's own has its own word for where the pull request has got to:
    `queued`, or `failed` while its checks there have. That's said in place of `queued`,
    and alone where the queue couldn't be asked for the place."""
    if pr.queued is not None:
        return queued(pr.queued, pr.queue if of else 0)
    word = pr.stage or "queued"
    return queued(pr.place, pr.queue if of else 0, word) if pr.place else word


def held(pr: PullRequest) -> Text:
    """One a merge queue that isn't GitHub's has waiting to go in, which isn't in the queue
    yet, whatever the queue's comment on it says: like `not queued: needs approval`, with
    what holds it back. Red while that's its checks having failed, and amber otherwise, as
    its checks would be: it's still for you to get it in. Held back by nothing but its
    checks still running, it's `» running`, as any other with its checks running is: it
    goes in once they pass."""
    if pr.held == (zippy.PENDING,):
        return Text("» running", style=render.AMBER)
    said = "not queued" + (f": {', '.join(pr.held)}" if pr.held else "")
    return Text(said, style=render.ERROR if zippy.FAILED in pr.held else render.AMBER)


def checks(pr: PullRequest, manual: bool = False) -> Text:
    """How the checks its merge waits on stand: `✕ 2` with how many have failed, `» running`
    or `✓`.

    One in the merge queue says where it is in that instead, like `queued 3`, or just
    `queued` or `failed` where the queue isn't GitHub's and couldn't be asked for the
    place: its checks are the queue's business by then. How long the queue is goes for
    every pull request in it, so that's said once, by the list, and not here. One that
    queue has waiting to go in says it isn't queued yet, and what holds it back: see `held`.

    `manual` is one you've left out of the updates oo makes to branches itself, which is
    said after, like `✕ 2 · no auto-update`: if its checks fail, having them run again is
    up to you.
    """
    found = pr.checks
    if pr.open and pr.in_queue:
        # Amber while the queue's own checks have failed on it, which is for the queue to
        # try again or let it go for.
        return Text(place(pr), style=render.AMBER if pr.troubled else render.BLUE)
    if not pr.open:
        return Text("")
    if pr.waiting:
        cell = held(pr)
    elif found is None or not found.total:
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
    if pr.open and pr.in_queue:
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
    `queued 3 of 22` in the merge queue, or `not queued: needs approval` waiting to go in."""
    if pr.open and pr.in_queue:
        return place(pr, of=True)
    if pr.open and pr.waiting and pr.held == (zippy.PENDING,):
        return f"{pr.state} »"
    if pr.open and pr.waiting:
        return held(pr).plain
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
