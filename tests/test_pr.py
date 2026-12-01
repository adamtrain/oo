from __future__ import annotations

from datetime import UTC, datetime, timedelta

from oo.github import Check, Checks, Detail, PullRequest, Remark, Reviewer, Reviews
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
    assert pr.checks(pull(checks=Checks("failing", passed=26, failed=1))).plain == "✕ 1 of 27"
    assert pr.checks(pull(checks=Checks("running", passed=16, running=4))).plain == "» 4 of 20"
    assert pr.checks(pull(checks=Checks("passing", passed=27, skipped=9))).plain == "✓ 27"
    assert pr.checks(pull(checks=Checks())).plain == ""
    assert pr.checks(pull()).plain == ""
    assert pr.checks(pull("merged", checks=Checks("failing", failed=1))).plain == ""
    # In the merge queue, its place there stands in for its checks.
    queued = pull("approved", checks=Checks("running", running=4), queued=3, queue=22)
    assert pr.checks(queued).plain == "queued 3"
    assert pr.checks(pull(queued=1)).plain == "queued 1"
    # And for its reviews: who approved it and what's still open are behind it.
    waiting = pull("approved", reviews=Reviews(approved=("s",), threads=2), queued=3)
    assert pr.reviews(waiting, threads_block=True).plain == "queued"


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
    assert cell() == ""
    assert pr.reviews(pull()).plain == ""


def detail(**kwargs) -> Detail:
    return Detail(12, "Add the export", URL, kwargs.pop("state", "open"), base="main", **kwargs)


def test_merging_says_whats_in_the_way():
    blocked = detail(
        state="draft",
        conflicts=True,
        behind=True,
        checks=(Check("bk", "failed"), Check("lint", "running"), Check("unit", "passed")),
        reviewers=(Reviewer("alex", "changes requested"), Reviewer("platform", "asked")),
        remarks=(Remark("thread", "alex", "why?", where="a.py:1"),),
    )
    assert pr.merging(blocked, threads_block=True).plain == (
        "Not ready to merge: it's a draft; it conflicts with its base; 1 check failed; "
        "1 check is still running; alex asked for changes; a review is needed from platform; "
        "1 thread is unresolved; its base has moved on."
    )
    # Unless you've said otherwise, an unresolved thread isn't in the way.
    assert "thread" not in pr.merging(blocked).plain
    assert pr.merging(detail(blocked=True)).plain == (
        "Not ready to merge: GitHub won't merge it yet."
    )


def test_a_stale_approval_is_in_the_way_and_reads_as_one():
    stale = detail(reviewers=(Reviewer("sam", "stale approval", NOW),))
    assert pr.merging(stale).plain == (
        "Not ready to merge: sam approved it before the latest work was pushed."
    )
    assert "  sam  stale approval  just now" in pr.page(stale, NOW).plain


def test_the_page_leaves_checks_to_the_merge_queue():
    queued = detail(state="approved", queued=2, queue=9, checks=(Check("bk", "failed"),))
    page = pr.page(queued, NOW).plain
    assert "In the merge queue: 2 of 9." in page
    assert "Checks" not in page and "bk" not in page
    assert pr.fix(queued) == ""


def test_an_ignored_thread_is_neither_unresolved_nor_handed_to_claude():
    found = detail(
        remarks=(
            Remark("thread", "alex", "Why not reuse?", NOW, "a.py:1", id="T1"),
            Remark("thread", "kim", "FYI, no action.", NOW, "b.py:2", id="T2", ignored=True),
        )
    )
    page = pr.page(found, NOW).plain
    assert "Unresolved threads  1\n  alex · just now · a.py:1 · unresolved" in page
    assert "Conversation  1 said, oldest first\n  kim · just now · b.py:2 · ignored" in page
    assert "FYI" not in pr.address(found) and "1 unresolved review thread" in pr.address(found)


def test_merging_says_when_nothing_is():
    assert pr.merging(detail(state="approved", auto_merge=True)).plain == (
        "Ready to merge. Auto-merge is on."
    )
    assert pr.merging(detail(queued=3)).plain == "In the merge queue: 3."
    assert pr.merging(detail(queued=3, queue=22)).plain == "In the merge queue: 3 of 22."
    assert pr.merging(detail(state="merged")).plain == "It's merged."


def test_the_page_puts_what_wants_you_first_and_folds_away_the_rest():
    found = detail(
        additions=335,
        deletions=53,
        files=4,
        updated=NOW - timedelta(hours=2),
        checks=(
            Check("buildkite/web", "failed", "https://buildkite.com/b/1"),
            Check("lint", "running"),
            Check("unit", "passed"),
            Check("docs", "skipped"),
        ),
        reviewers=(
            Reviewer("sam", "approved", NOW - timedelta(hours=1)),
            Reviewer("platform", "asked"),
        ),
        remarks=(
            Remark("comment", "alex", "Looks risky.\n\nSee below.", NOW - timedelta(hours=4)),
            Remark(
                "thread",
                "kim",
                "Old point.",
                NOW - timedelta(hours=3),
                where="b.py:2",
                resolved=True,
            ),
            Remark(
                "thread",
                "alex",
                "Why not reuse?",
                NOW - timedelta(hours=3),
                where="src/a.py:12",
                replies=2,
            ),
            Remark("review", "alex", "A few notes.", NOW - timedelta(hours=2), said="commented"),
            Remark("comment", "greptile", "## Report\n" + "x\n" * 50, NOW, bot=True),
        ),
    )
    page = pr.page(found, NOW).plain
    assert page.startswith(
        "#12 Add the export\n"
        "open · into main · +335 -53 in 4 files · updated 2h ago\n\n"
        "Not ready to merge: 1 check failed; 1 check is still running; "
        "a review is needed from platform.\n"
    )
    # Only the checks worth a look are named: the rest are counted.
    assert (
        "Checks  1 failed · 1 running · 1 passed · 1 skipped\n  ✕ buildkite/web\n  » lint\n\n"
        in page
    )
    assert "unit" not in page and "docs" not in page
    assert "Reviewers\n  sam  approved  1h ago\n  platform  asked\n" in page
    assert (
        "Unresolved threads  1\n"
        "  alex · 3h ago · src/a.py:12 · unresolved · 2 replies\n"
        "    Why not reuse?\n"
    ) in page
    said = page[page.index("Conversation") :]
    assert said.startswith(
        "Conversation  4 said, oldest first\n  alex · 4h ago\n    Looks risky.\n    See below.\n"
    )
    assert "  kim · 3h ago · b.py:2 · resolved\n    Old point.\n" in said
    assert "  alex · 2h ago · commented\n    A few notes.\n" in said
    # What a bot wrote is only mentioned.
    assert said.endswith("  greptile · just now  (written by a bot)")
    assert "Report" not in page


def test_a_long_remark_is_cut_short():
    long = Remark("comment", "alex", "\n".join(f"line {i}" for i in range(10)), NOW)
    page = pr.page(detail(remarks=(long,)), NOW).plain
    assert "    line 5\n    and 4 more lines" in page and "line 6" not in page


def test_a_pull_request_with_nothing_on_it_yet():
    page = pr.page(detail(), NOW).plain
    assert "Checks  none" in page and "nobody yet" in page and "Conversation  nothing yet" in page
