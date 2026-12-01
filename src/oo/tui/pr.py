"""How a pull request reads in oo: a few words in the list, and a page in the details."""

from __future__ import annotations

from datetime import datetime

from rich.text import Text

from .. import render
from ..github import STALE, Check, Detail, PullRequest, Remark
from . import links

# How many lines of what someone wrote to show, and how long each can be.
LINES, WIDTH = 6, 160
MARKS = {
    "failed": ("✕", render.ERROR),
    "running": ("»", render.AMBER),
    "passed": ("✓", render.GREEN),
}


def number(pr: PullRequest) -> Text:
    """Its number, linked, and its state if that's anything other than open: draft, merged
    or closed."""
    cell = Text(f"#{pr.number}", style=links.to(pr.url) if pr.url else "")
    if pr.state in ("draft", "merged", "closed"):
        cell.append(f" {pr.state}", style=render.PR_LOOKS.get(pr.state, render.FAINT))
    return cell


def queued(place: int, of: int = 0) -> str:
    """Where it is in the merge queue, like `queued 3 of 22`."""
    return f"queued {place} of {of}" if of >= place else f"queued {place}"


def checks(pr: PullRequest) -> Text:
    """How its checks stand, like `✕ 1 of 27`, `» 4 of 27` or `✓ 27`.

    One in the merge queue says where it is in that instead, like `queued 3`: its checks
    are the queue's business by then. How long the queue is goes for every pull request in
    it, so that's said once, by the list, and not here.
    """
    found = pr.checks
    if pr.open and pr.queued is not None:
        return Text(queued(pr.queued), style=render.GREEN)
    if not pr.open or found is None or not found.total:
        return Text("")
    if found.state == "failing":
        return Text(f"✕ {found.failed} of {found.total}", style=render.ERROR)
    if found.state == "running":
        return Text(f"» {found.running} of {found.total}", style=render.AMBER)
    return Text(f"✓ {found.passed}", style=render.GREEN)


def reviews(pr: PullRequest, threads_block: bool = False) -> Text:
    """Where its reviews have got to: `changes: sam`, `approved`, `stale approval`, `in review`
    or `2 commented`. In the merge queue it's `queued`, and that's all: its reviews are done
    with, and so are its threads.

    It's how things stand, not a tally: one approval of the work as it is makes it
    `approved`, and nobody is counted who's still to answer. An approval from before work
    was last pushed is a `stale approval`, never an approval. Unresolved threads are
    counted quietly, unless `threads_block` says they hold it up.
    """
    found = pr.reviews
    if pr.open and pr.queued is not None:
        return Text("queued", style=render.GREEN)
    if not pr.open or found is None:
        return Text("")
    if found.changes:
        cell = Text(f"changes: {', '.join(found.changes)}", style=render.AMBER)
    elif found.approved:
        cell = Text("approved", style=render.GREEN)
    elif found.stale:
        cell = Text(STALE, style=render.AMBER)
    elif found.waiting:
        cell = Text("in review", style=render.FAINT)
    elif found.commented:
        cell = Text(f"{len(found.commented)} commented", style=render.FAINT)
    else:
        cell = Text("")
    if found.threads:
        cell.append(" · " if cell.plain else "", style=render.FAINT)
        cell.append(f"{found.threads} open", style=render.AMBER if threads_block else render.FAINT)
    return cell


def merging(detail: Detail, threads_block: bool = False) -> Text:
    """Whether it can merge, and if not, what's in the way.

    Unresolved threads are only in the way with `threads_block`: GitHub merges with them open.
    """
    if detail.state in ("merged", "closed"):
        return Text(f"It's {detail.state}.", style=render.FAINT)
    if detail.queued is not None:
        place = queued(detail.queued, detail.queue).removeprefix("queued ")
        return Text(f"In the merge queue: {place}.", style=f"bold {render.GREEN}")
    tally = detail.tally
    asked = [reviewer.name for reviewer in detail.reviewers if reviewer.state == "asked"]
    changes = [r.name for r in detail.reviewers if r.state == "changes requested"]
    stale = [r.name for r in detail.reviewers if r.state == STALE]
    approved = any(r.state == "approved" for r in detail.reviewers)
    threads = len(detail.unresolved) if threads_block else 0
    waits = [
        "it's a draft" if detail.state == "draft" else "",
        "it conflicts with its base" if detail.conflicts else "",
        f"{tally.failed} check{'s' if tally.failed != 1 else ''} failed" if tally.failed else "",
        f"{tally.running} check{'s are' if tally.running != 1 else ' is'} still running"
        if tally.running
        else "",
        f"{' and '.join(changes)} asked for changes" if changes else "",
        f"{' and '.join(stale)} approved it before the latest work was pushed"
        if stale and not approved
        else "",
        f"a review is needed from {', '.join(asked)}"
        if asked and detail.state != "approved"
        else "",
        f"{threads} thread{'s are' if threads != 1 else ' is'} unresolved" if threads else "",
        "its base has moved on" if detail.behind else "",
    ]
    waits = [wait for wait in waits if wait]
    if not waits and detail.blocked:
        waits = ["GitHub won't merge it yet"]
    if waits:
        return Text.assemble(("Not ready to merge: ", "bold"), "; ".join(waits) + ".")
    extra = " Auto-merge is on." if detail.auto_merge else ""
    return Text(f"Ready to merge.{extra}", style=f"bold {render.GREEN}")


def _check(check: Check) -> Text:
    mark, look = MARKS.get(check.state, ("·", render.FAINT))
    return Text.assemble(
        (f"  {mark} ", look), (check.name, links.to(check.url, "underline") if check.url else "")
    )


def _said(remark: Remark, now: datetime) -> list[Text]:
    """One thing someone said: who, when and where, then the start of what they wrote."""
    about = [(remark.author, "bold"), (render.ago(remark.when, now), render.FAINT)]
    if remark.kind == "review":
        about.append((remark.said, render.FAINT))
    if remark.kind == "thread":
        about.append((remark.where, render.FAINT))
        about.append(
            ("resolved", render.FAINT)
            if remark.resolved
            else ("ignored", render.FAINT)
            if remark.ignored
            else ("unresolved", render.AMBER)
        )
        if remark.replies:
            replies = f"{remark.replies} repl{'y' if remark.replies == 1 else 'ies'}"
            about.append((replies, render.FAINT))
    head = Text("  ")
    for i, (part, look) in enumerate(part for part in about if part[0]):
        head.append(" · " if i else "", style=render.FAINT)
        head.append(part, style=look)
    if remark.bot:
        # What programs write runs long, and is theirs to read on GitHub.
        return [head.append("  (written by a bot)", style=render.FAINT)]
    written = [line.rstrip() for line in remark.body.strip().splitlines() if line.strip()]
    lines = [
        Text("    ").append_text(links.linked(f"{line[:WIDTH]}{'…' if len(line) > WIDTH else ''}"))
        for line in written[:LINES]
    ]
    if len(written) > LINES:
        lines.append(Text(f"    and {len(written) - LINES} more lines", style=render.FAINT))
    return [head, *lines]


def page(detail: Detail, now: datetime, threads_block: bool = False) -> Text:
    """A pull request, top to bottom: what it is, whether it can merge, its checks, who's
    reviewing it, and everything that's been said, with what's unresolved first.

    A thread you've ignored goes with the rest of what's been said, not with the unresolved.
    """
    size = f"+{detail.additions} -{detail.deletions} in {detail.files} file"
    size += "" if detail.files == 1 else "s"
    about = [detail.state, f"into {detail.base}" if detail.base else "", size]
    about.append(f"updated {render.ago(detail.updated, now)}" if detail.updated else "")
    number = links.to(detail.url, render.FAINT) if detail.url else render.FAINT
    lines = [
        Text.assemble(
            (f"#{detail.number}", number),
            " ",
            (detail.title, "bold"),
        ),
        Text(" · ".join(part for part in about if part), style=render.FAINT),
        Text(""),
        merging(detail, threads_block),
    ]

    # Once it's in the merge queue its checks are the queue's to worry about, not yours.
    if detail.queued is None:
        tally = detail.tally
        counted = [
            f"{tally.failed} failed" if tally.failed else "",
            f"{tally.running} running" if tally.running else "",
            f"{tally.passed} passed" if tally.passed else "",
            f"{tally.skipped} skipped" if tally.skipped else "",
        ]
        lines += [Text(""), Text.assemble(("Checks", f"bold {render.ACCENT}"), "  ")]
        lines[-1].append(" · ".join(c for c in counted if c) or "none", style=render.FAINT)
        # The ones that passed or were skipped are only counted: there can be dozens.
        lines += [_check(check) for check in detail.checks if check.state in ("failed", "running")]

    lines += [Text(""), Text("Reviewers", style=f"bold {render.ACCENT}")]
    looks = {"approved": render.GREEN, STALE: render.AMBER, "changes requested": render.AMBER}
    for reviewer in detail.reviewers:
        when = f"  {render.ago(reviewer.when, now)}" if reviewer.when else ""
        lines.append(
            Text.assemble(
                f"  {reviewer.name}  ",
                (reviewer.state, looks.get(reviewer.state, render.FAINT)),
                (when, render.FAINT),
            )
        )
    if not detail.reviewers:
        lines.append(Text("  nobody yet", style=render.FAINT))

    open_threads = detail.unresolved
    rest = [r for r in detail.remarks if r not in open_threads]
    if open_threads:
        look = render.AMBER if threads_block else render.ACCENT
        lines += [
            Text(""),
            Text(f"Unresolved threads  {len(open_threads)}", style=f"bold {look}"),
        ]
        for remark in open_threads:
            lines += _said(remark, now)
    lines += [Text(""), Text.assemble(("Conversation", f"bold {render.ACCENT}"), "  ")]
    lines[-1].append(
        f"{len(rest)} said, oldest first" if rest else "nothing yet", style=render.FAINT
    )
    for remark in rest:
        lines += _said(remark, now)
    return Text("\n").join(lines)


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
