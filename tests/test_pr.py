from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from rich.console import Console

from oo import prompts, render
from oo.github import Check, Checks, Detail, PullRequest, Remark, Reviews
from oo.tui import pr

NOW = datetime(2026, 9, 30, 12, 0, tzinfo=UTC)
URL = "https://github.com/acme/widgets/pull/12"


def pull(state: str = "open", **kwargs) -> PullRequest:
    return PullRequest(12, state, URL, **kwargs)


def test_number_says_more_only_when_theres_more_to_say():
    assert pr.number(pull()).plain == "#12"
    assert pr.number(pull("approved")).plain == "#12"  # the Review column says that
    assert pr.number(pull("draft")).plain == "#12 draft"
    assert pr.number(pull("merged")).plain == "#12 merged"


def test_checks_in_a_few_characters():
    assert pr.checks(pull(checks=Checks("failing", passed=26, failed=1))).plain == "✕ 1"
    assert pr.checks(pull(checks=Checks("running", passed=16, running=4))).plain == "» running"
    assert pr.checks(pull(checks=Checks("passing", passed=27, skipped=9))).plain == "✓"
    assert pr.checks(pull(checks=Checks())).plain == ""
    assert pr.checks(pull()).plain == ""
    assert pr.checks(pull("merged", checks=Checks("failing", failed=1))).plain == ""
    # In the merge queue, its place there stands in for its checks.
    queued = pull("approved", checks=Checks("running", running=4), queued=3, queue=22)
    assert pr.checks(queued).plain == "queued 3"
    assert pr.checks(pull(queued=1)).plain == "queued 1"
    assert pr.checks(queued).style == render.BLUE  # on its way, which isn't yet done
    # One you've left out of the updates oo makes itself says so, whatever its checks say.
    failed = pull(checks=Checks("failing", passed=26, failed=1))
    assert pr.checks(failed, manual=True).plain == "✕ 1 · no auto-update"
    assert pr.checks(pull(), manual=True).plain == "no auto-update"
    assert pr.checks(pull(queued=1), manual=True).plain == "queued 1"
    assert pr.checks(pull("merged"), manual=True).plain == ""
    # A queue that isn't GitHub's has its own word for it, and no place unless it's asked.
    boxed = pull("approved", checks=Checks("passing", passed=4), box="IC_1", ticked=True)
    assert pr.checks(replace(boxed, stage="testing")).plain == "testing"
    assert pr.checks(replace(boxed, stage="queued")).style == render.BLUE
    assert pr.reviews(replace(boxed, stage="testing")).plain == "queued"
    assert pr.standing(replace(boxed, stage="queued")) == "queued"
    # Amber while the queue's own checks have failed on it.
    assert pr.checks(replace(boxed, stage="failed")).plain == "failed"
    assert pr.checks(replace(boxed, stage="failed")).style == render.AMBER
    # In the queue with its box unticked, as the queue leaves it on its way to merging.
    assert pr.checks(replace(boxed, ticked=False, stage="queued")).plain == "queued"
    # Where the queue could be asked, its place there follows its word, as with GitHub's.
    placed = replace(boxed, stage="queued", place=3, queue=78)
    assert pr.checks(placed).plain == "queued 3" and pr.standing(placed) == "queued 3 of 78"
    assert pr.checks(replace(placed, stage="failed")).plain == "failed 3"
    assert pr.standing(replace(placed, stage="failed")) == "failed 3 of 78"
    # And none where it isn't in the line it's said to be in, though the line has a length.
    assert pr.standing(replace(placed, place=0)) == "queued"
    # Where the queue's own site has it waiting to go in, it isn't in the queue, whatever
    # the comment says: it says so, and what holds it back, red for its checks failing.
    held = replace(boxed, stage="queued", queue=78, waiting=True, held=("needs approval",))
    assert not held.in_queue and held.merging  # its box is still ticked
    assert pr.checks(held).plain == "not queued: needs approval"
    assert pr.checks(held).style == render.AMBER
    assert pr.standing(held) == "not queued: needs approval"
    assert pr.reviews(held).plain != "queued"  # its reviews are its own business again
    # Held back by nothing but its checks still running, it's running, as any other is.
    running = replace(held, held=("waiting on checks",))
    assert pr.checks(running).plain == "» running"
    assert pr.checks(running).style == render.AMBER
    assert pr.standing(running) == "approved »"
    assert pr.checks(running, manual=True).plain == "» running · no auto-update"
    stuck = replace(held, held=("needs approval", "checks failed"))
    assert pr.checks(stuck).plain == "not queued: needs approval, checks failed"
    assert pr.checks(stuck).style == render.ERROR
    assert pr.checks(replace(held, held=())).plain == "not queued"
    # And with its checks failed, they're for oo to update its branch for, as for any other.
    assert replace(held, checks=Checks("failing", failed=1)).failing
    assert not replace(held, waiting=False, checks=Checks("failing", failed=1)).failing
    assert pr.checks(held, manual=True).plain == "not queued: needs approval · no auto-update"
    # Ticked and still waiting to go in, it's its checks as ever.
    assert pr.checks(replace(boxed, stage="waiting")).plain == "✓"
    assert pr.checks(boxed).plain == "✓"
    # And for its reviews: who approved it and what's still open are behind it.
    waiting = pull("approved", reviews=Reviews(approved=("s",), threads=2), queued=3)
    assert pr.reviews(waiting, threads_block=True).plain == "queued"
    assert pr.reviews(waiting).style == render.BLUE


def test_reviews_in_a_few_words():
    def cell(**kwargs) -> str:
        return pr.reviews(pull(reviews=Reviews(**kwargs))).plain

    assert cell(changes=("alex",), approved=("sam",)) == "changes: alex"
    assert cell(approved=("sam", "kim"), waiting=2) == "approved"
    assert cell(waiting=4, commented=("sam",)) == "in review"
    assert cell(commented=("sam",)) == "1 commented"
    assert cell(approved=("sam",), threads=2) == "approved · 2 open"
    assert cell(threads=1) == "1 open"
    # An approval from before the latest work is never counted as one.
    assert cell(stale=("sam",)) == "stale approval"
    assert cell(stale=("sam", "kim"), waiting=1) == "stale approval"
    assert cell(approved=("kim",), stale=("sam",)) == "approved"  # one that stands is enough
    # Unless GitHub wants more before it merges, like a code owner's: then it's not there yet.
    assert cell(approved=("sam",), short=True) == "in review"
    assert cell(approved=("sam",), stale=("kim",), short=True, threads=1) == "in review · 1 open"
    assert cell(stale=("sam",), short=True) == "stale approval"
    assert cell() == ""
    assert pr.reviews(pull()).plain == ""


def detail(**kwargs) -> Detail:
    return Detail(12, URL, kwargs.pop("state", "open"), **kwargs)


def read(thread: Remark, full: bool = False) -> str:
    """A thread as it reads in the list, cut short or in `full`."""
    console = Console(width=200, color_system=None)
    with console.capture() as capture:
        console.print(pr.thread(thread, NOW, full))
    return "\n".join(line.rstrip() for line in capture.get().rstrip().splitlines())


def test_how_it_stands_in_a_word_or_two():
    assert pr.standing(pull()) == "open"
    assert pr.standing(pull("approved", checks=Checks("passing", passed=3))) == "approved ✓"
    assert pr.standing(pull(checks=Checks("failing", failed=1))) == "open ✕"
    assert pr.standing(pull(checks=Checks("running", running=1))) == "open »"
    assert pr.standing(pull("merged", checks=Checks("failing", failed=1))) == "merged"
    # In the merge queue, where it is in that is what there is to know.
    assert pr.standing(pull("approved", queued=3, queue=22)) == "queued 3 of 22"


def test_a_thread_is_cut_short_until_its_opened():
    reply = Remark("comment", "sam", "It can't be.\n\n\nSee b.py.", NOW - timedelta(hours=1))
    thread = Remark(
        "thread",
        "alex",
        "Why not reuse?",
        NOW - timedelta(hours=3),
        where="src/a.py:12",
        replies=2,
        follows=(reply,),
    )
    assert read(thread) == "▸ alex · 3h ago · src/a.py:12 · 2 replies\n    Why not reuse?"
    # How many of its comments you've neither answered nor reacted to comes last.
    fresh = Remark("thread", "alex", "Why?", NOW - timedelta(hours=3), replies=2, new=2)
    assert read(fresh) == "▸ alex · 3h ago · 2 replies · 2 new\n    Why?"
    # Opened, it's everything said in it, and it says so if GitHub has more than oo was sent.
    assert read(thread, full=True) == (
        "▾ alex · 3h ago · src/a.py:12 · 2 replies\n"
        "    Why not reuse?\n\n"
        "  sam · 1h ago\n"
        "    It can't be.\n\n"
        "    See b.py.\n\n"
        "  and 1 more reply, on GitHub"
    )


def test_a_long_thread_is_all_there_once_opened():
    wide = "x" * 180
    long = Remark("thread", "alex", "\n".join([wide, *(f"line {i}" for i in range(9))]), NOW)
    short = read(long)
    assert f"    {'x' * 160}…\n    line 0" in short
    assert short.endswith("    line 4\n    and 4 more lines") and "line 5" not in short
    full = read(long, full=True)
    assert wide in full and full.endswith("    line 8") and "more lines" not in full


def test_what_a_bot_wrote_is_only_mentioned_until_its_opened():
    bot = Remark("thread", "greptile", "## Report\nlots", NOW, where="a.py:1", bot=True)
    assert read(bot) == "▸ greptile · just now · a.py:1  (written by a bot)"
    assert read(bot, full=True).endswith("    ## Report\n    lots")


def test_an_ignored_thread_is_neither_unresolved_nor_handed_to_claude():
    found = detail(
        threads=(
            Remark("thread", "alex", "Why not reuse?", NOW, "a.py:1", id="T1"),
            Remark("thread", "kim", "FYI, no action.", NOW, "b.py:2", id="T2", ignored=True),
        )
    )
    assert [thread.id for thread in found.unresolved] == ["T1"]
    assert prompts.threads(found) == "- a.py:1 (alex):\n  Why not reuse?"


def test_checks_in_the_merge_queue_arent_yours_to_fix():
    failed = (Check("bk", "failed", "https://buildkite.com/b/1"), Check("unit", "passed"))
    assert prompts.checks(detail(checks=failed)) == "- bk: https://buildkite.com/b/1"
    assert detail(queued=2, queue=9, checks=failed).failed == ()
    assert prompts.checks(detail(queued=2, queue=9, checks=failed)) == ""
    assert prompts.checks(detail(checks=(Check("unit", "passed"),))) == ""


def test_the_number_is_blue_while_github_is_to_merge_it_itself_or_its_queued_then_purple():
    def color(pr: PullRequest) -> str | None:
        style = pr_number(pr).style
        return style.color.name if not isinstance(style, str) and style.color else None

    pr_number = pr.number
    assert color(pull(automerge=True)) == render.BLUE
    assert color(pull("approved", automerge=True)) == render.BLUE
    assert color(pull()) is None
    assert color(pull("merged", automerge=True)) == render.PURPLE  # it's done with by then
    assert color(pull("approved", queued=3, queue=22)) == render.BLUE  # as it is once queued
    assert color(pull("merged", queued=1)) == render.PURPLE
    assert pr.number(pull(automerge=True)).plain == "#12"  # and it's all that says so
