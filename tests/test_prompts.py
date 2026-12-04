from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from conftest import raw_env

from oo import prompts
from oo.envs import Env
from oo.github import BranchStatus, Check, Detail, PullRequest, Remark


def parse(text: str, name: str = "review", suffix: str = ".md") -> prompts.Prompt:
    return prompts.parse(text, name, Path(f"/lib/{name}{suffix}"))


def test_folder_is_oo_among_your_data_files(monkeypatch, tmp_path):
    monkeypatch.delenv("OO_PROMPTS", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert prompts.folder() == tmp_path / ".local" / "share" / "oo"


def test_folder_follows_xdg_and_your_own_choice(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.delenv("OO_PROMPTS", raising=False)
    assert prompts.folder() == tmp_path / "data" / "oo"
    monkeypatch.setenv("OO_PROMPTS", str(tmp_path / "mine"))
    assert prompts.folder() == tmp_path / "mine"


def test_a_plain_file_is_a_prompt_named_after_itself():
    prompt = parse("Summarize the branch.\n", "standup", ".txt")
    assert (prompt.title, prompt.description, prompt.body) == (
        "standup",
        "",
        "Summarize the branch.",
    )
    assert prompt.blanks == []


def test_front_matter_gives_a_title_and_description_and_stays_out_of_the_body():
    prompt = parse('---\ntitle: "Review a PR"\ndescription: read the diff\n---\n\nReview {{pr}}.\n')
    assert (prompt.title, prompt.description) == ("Review a PR", "read the diff")
    assert prompt.body == "Review {{pr}}."


def test_a_markdown_heading_is_the_title_and_stays_in_the_body():
    prompt = parse("# Fix the build\n\nFix it.")
    assert prompt.title == "Fix the build"
    assert prompt.body.startswith("# Fix the build")
    assert parse("# Not a heading here", suffix=".txt").title == "review"


def test_blanks_come_once_each_in_order_with_what_they_start_as():
    prompt = parse("{{ pr }} on {{branch}}: {{focus=tests and types}}, {{pr}}, {{branch = main }}")
    assert prompt.blanks == [
        prompts.Blank("pr"),
        prompts.Blank("branch", "main"),
        prompts.Blank("focus", "tests and types"),
    ]


def test_fill_uses_what_you_gave_then_what_it_starts_as():
    prompt = parse("Review {{pr}} for {{focus=tests}} and {{focus}}.")
    assert prompt.fill({"pr": "#12", "focus": ""}) == "Review #12 for tests and tests."
    assert prompt.fill({"pr": "#12", "focus": "types"}) == "Review #12 for types and types."
    assert prompt.fill({}) == "Review  for tests and tests."


def test_other_peoples_braces_are_left_alone():
    prompt = parse("Use ${{ github.ref }} and {{ not a name }} and {single}.")
    assert prompt.blanks == []
    assert prompt.fill({}) == prompt.body


def test_library_finds_prompts_in_folders_and_skips_the_rest(tmp_path):
    (tmp_path / "review").mkdir()
    (tmp_path / ".git").mkdir()
    (tmp_path / "review" / "pr.md").write_text("Review {{pr}}.")
    (tmp_path / "Standup.txt").write_text("What changed?")
    (tmp_path / "empty.md").write_text("---\ntitle: nothing\n---\n")
    (tmp_path / "notes.json").write_text("{}")
    (tmp_path / ".hidden.md").write_text("no")
    (tmp_path / ".git" / "x.md").write_text("no")
    (tmp_path / "binary.md").write_bytes(b"\xff\xfe\x00")
    assert [p.name for p in prompts.library(tmp_path)] == ["review/pr", "Standup"]


def test_library_of_a_folder_that_isnt_there_is_empty(tmp_path):
    assert prompts.library(tmp_path / "nope") == []


def test_about_fills_in_what_oo_knows():
    env = Env.from_json(raw_env("1", "sam/feat", name="feat"))
    pr = PullRequest(12, "open", "https://github.com/acme/widgets/pull/12")
    about = prompts.about(env, BranchStatus(pr=pr))
    evidence = about.pop("evidence")
    assert about == {
        "branch": "sam/feat",
        "repo": "widgets",
        "env": "feat",
        "pr": "#12",
        "pr_url": "https://github.com/acme/widgets/pull/12",
        "ticket_url": "",
        "threads": "",
        "checks": "",
        "ticket": "",
    }
    assert evidence.startswith("/tmp/oo-evidence/")
    assert prompts.about(env, None)["pr"] == ""


def test_about_fills_in_the_ticket_a_branch_is_named_for_and_where_it_lives(monkeypatch):
    monkeypatch.delenv("OO_TICKET_URL", raising=False)
    env = Env.from_json(raw_env("1", "sam/fde-924-end-date"))
    tickets = "https://acme.atlassian.net/browse/{}"
    about = prompts.about(env, None, tickets=tickets)
    assert (about["ticket"], about["ticket_url"]) == (
        "FDE-924",
        "https://acme.atlassian.net/browse/FDE-924",
    )
    # Without the settings saying where tickets live, there's only its name.
    assert prompts.about(env, None)["ticket_url"] == ""
    assert prompts.about(env, None)["ticket"] == "FDE-924"


def test_each_use_gets_an_evidence_folder_of_its_own():
    at = datetime(2026, 12, 4, 9, 30, 5, tzinfo=UTC)
    first, second = prompts.evidence_folder(at), prompts.evidence_folder(at)
    assert first.startswith("/tmp/oo-evidence/20261204-093005-")
    assert first != second


def test_a_run_knows_its_evidence_folder_only_when_it_asks_for_one():
    values = {"evidence": "/tmp/oo-evidence/x", "branch": "sam/feat"}
    asks = prompts.parse("Check {{branch}}. Keep screenshots in {{evidence}}.", "c", Path("c.md"))
    assert asks.run(values).evidence == "/tmp/oo-evidence/x"
    plain = prompts.parse("Check {{branch}}.", "p", Path("p.md"))
    assert plain.run(values).evidence == ""
    swarm = prompts.parse(
        "Check it.\n\n## agent: ui\nScreenshots in {{evidence}}/ui.\n\n## agent: api\nCall it.",
        "s",
        Path("s.md"),
    )
    assert swarm.run(values).evidence == "/tmp/oo-evidence/x"


def test_ticket_is_a_key_a_prompt_can_be_on():
    assert prompts.keys("ticket") == ("ticket",)
    assert prompts.keys("checks, ticket, threads") == ("threads", "checks", "ticket")


def test_about_fills_in_a_pull_requests_threads_and_checks_once_its_details_have_them():
    env = Env.from_json(raw_env("1", "sam/feat", name="feat"))
    url = "https://github.com/acme/widgets/pull/12"
    detail = Detail(
        12,
        url,
        "open",
        checks=(Check("bk/web", "failed", "https://bk.example/1"), Check("lint", "failed")),
        threads=(
            Remark("thread", "alex", "Why not reuse?\nSee b.py.", where="src/a.py:12"),
            Remark("thread", "kim", "Done.", where="b.py:2", resolved=True),
            Remark("thread", "lee", "Overall, fine."),
        ),
    )
    known = prompts.about(env, None, detail)
    assert known["threads"] == (
        "- src/a.py:12 (alex):\n  Why not reuse?\n  See b.py.\n\n- general (lee):\n  Overall, fine."
    )
    assert known["checks"] == "- bk/web: https://bk.example/1\n- lint"
    # The pull request is the one its details read, where the list hasn't one to go by.
    assert (known["pr"], known["pr_url"]) == ("#12", url)
    # One that's merged or closed has nothing left to do about either.
    merged = prompts.about(env, None, Detail(12, url, "merged", checks=detail.checks))
    assert (merged["checks"], merged["threads"], merged["pr"]) == ("", "", "")
    assert set(prompts.KEYS) < set(prompts.KNOWN)


def test_a_file_can_say_which_keys_its_on():
    assert parse("Go.").keys == ()
    assert parse("---\nkeys: threads\n---\nGo.").keys == ("threads",)
    # In their own order, whatever order and case they're written in, and nothing else.
    assert parse("---\nkeys: Checks, threads, merge\n---\nGo.").keys == ("threads", "checks")
    found = [parse(f"---\nkeys: {keys}\n---\nGo.", name) for name, keys in
             (("a", "threads"), ("b", "checks"), ("c", "checks threads"), ("d", ""))]  # fmt: skip
    assert [p.name for p in prompts.on_key(prompts.THREADS, found)] == ["a", "c"]
    assert [p.name for p in prompts.on_key(prompts.CHECKS, found)] == ["b", "c"]
    # It's kept in the file, after the rest of what oo reads.
    draft = prompts.Draft(name="fix", send="run", keys=("checks", "threads"), body="Go.")
    assert draft.text == "---\nsend: run\nkeys: threads, checks\n---\nGo.\n"
    assert parse(draft.text).keys == ("threads", "checks")
    assert "keys" not in prompts.Draft(name="fix", body="Go.").text


TASK = """\
---
title: Self-review
---
You're reviewing {{branch}}.

## agent: correctness
Look for bugs.

## Agent: tests x2
Look for missing tests in {{area=the diff}}.

## then
Merge the reviews into one list for {{branch}}.
"""


def test_a_file_with_agent_headings_is_a_task():
    task = parse(TASK)
    assert [(a.name, a.copies, a.body) for a in task.agents] == [
        ("correctness", 1, "Look for bugs."),
        ("tests", 2, "Look for missing tests in {{area=the diff}}."),
    ]
    assert task.preamble == "You're reviewing {{branch}}."
    assert task.then == "Merge the reviews into one list for {{branch}}."
    assert task.count == 3
    assert [b.name for b in task.blanks] == ["branch", "area"]


def test_a_task_runs_each_agent_with_what_comes_above_them_and_blanks_filled():
    run = parse(TASK).run({"branch": "sam/feat"})
    assert run.title == "Self-review"
    assert run.agents == (
        ("correctness", "You're reviewing sam/feat.\n\nLook for bugs."),
        ("tests 1", "You're reviewing sam/feat.\n\nLook for missing tests in the diff."),
        ("tests 2", "You're reviewing sam/feat.\n\nLook for missing tests in the diff."),
    )
    assert run.then == "Merge the reviews into one list for sam/feat."
    assert run.text.startswith("## agent: correctness\n\nYou're reviewing sam/feat.")
    assert run.text.endswith("## then\n\nMerge the reviews into one list for sam/feat.")


def test_a_plain_prompt_runs_as_one_agent():
    prompt = parse("Review {{pr}}.")
    assert prompt.agents == () and prompt.count == 1
    run = prompt.run({"pr": "#12"})
    assert run.agents == (("review", "Review #12."),) and run.then == ""
    assert run.text == "Review #12."


def test_other_headings_dont_make_a_task():
    prompt = parse("## Background\n\nSome.\n\n## then\n\nDo it.")
    assert prompt.agents == () and prompt.then == ""


def test_a_task_needs_no_then_and_caps_runaway_copies():
    task = parse("## agent: a x500\nGo.\n\n## agent:\nUnnamed.\n\n## agent: empty\n")
    assert [(a.name, a.copies) for a in task.agents] == [("a", 20), ("agent 2", 1)]
    assert task.then == ""


def test_a_task_as_one_prompt_asks_for_its_agents_as_subagents():
    asked = parse(TASK).run({"branch": "sam/feat"}).orchestration
    assert asked.startswith("Use subagents for this. Start all 3 of the agents below at once")
    assert "## agent: correctness\n\nYou're reviewing sam/feat.\n\nLook for bugs." in asked
    assert asked.endswith(
        "## once they have all finished\n\nMerge the reviews into one list for sam/feat."
    )
    reported = parse("## agent: a\nGo.\n\n## agent: b\nStop.").run({}).orchestration
    assert reported.endswith("Tell me what each agent said, under its name.")
    # A plain prompt is itself.
    assert parse("Review {{pr}}.").run({"pr": "#12"}).orchestration == "Review #12."


def test_a_file_can_say_where_its_sent_and_what_runs_it():
    prompt = parse(
        "---\nsend: Desktop\nmodel: Sonnet\neffort: XHigh\nargs: --permission-mode plan\n---\nGo."
    )
    assert (prompt.send, prompt.model, prompt.effort, prompt.args) == (
        "desktop", "sonnet", "xhigh", "--permission-mode plan",
    )  # fmt: skip
    assert prompt.run({}).args == (
        "--model", "sonnet", "--effort", "xhigh", "--permission-mode", "plan",
    )  # fmt: skip
    # Yours for the once win, and no more arguments at all is a choice too.
    assert prompt.run({}, "--name 'my review'", "fable", "low").args == (
        "--model", "fable", "--effort", "low", "--name", "my review",
    )  # fmt: skip
    assert prompt.run({}, "").args == ("--model", "sonnet", "--effort", "xhigh")
    # It's Opus at high effort unless a file says another of the four, and of the five.
    assert parse("Go.").run({}).args == ("--model", "opus", "--effort", "high")
    unknown = parse("---\nmodel: gpt\neffort: huge\n---\nGo.")
    assert (unknown.model, unknown.effort) == ("", "")
    assert unknown.run({}, effort="huge").args == ("--model", "opus", "--effort", "high")
    assert parse(TASK + "\n").run({"branch": "b"}, model="haiku", effort="max").args == (
        "--model", "haiku", "--effort", "max",
    )  # fmt: skip
    # Each is said in words, least first.
    assert [prompts.effort(level) for level in prompts.EFFORTS] == [
        "low", "medium", "high", "extra high", "max",
    ]  # fmt: skip
    # Somewhere oo doesn't know is nowhere in particular, and the old name for one still works.
    assert parse("---\nsend: the moon\n---\nGo.").send == ""
    assert parse("---\nsend: agents\n---\nGo.").send == "background"
    with pytest.raises(prompts.Unusable, match="never closed"):
        prompt.run({}, "--effort 'high")


def test_a_prompt_is_sent_where_it_says():
    assert parse("Go.").goes() == "run"
    assert parse(TASK).goes() == "background"
    assert parse("---\nsend: copy\n---\nGo.").goes() == "copy"
    assert parse("---\nsend: background\n---\nGo.").goes() == "background"
    assert parse(f"---\nsend: run\n---\n{TASK}").goes() == "run"
    # With no environment there's only the clipboard.
    assert parse("---\nsend: desktop\n---\nGo.").goes(anywhere=False) == "copy"


def test_a_swarm_is_put_together_from_its_parts_and_comes_apart_again():
    agents = [prompts.Agent(" bugs ", "Look for bugs.\n"), prompts.Agent("tests", "Find gaps.", 2)]
    text = prompts.swarm("Review {{branch}}.\n", agents, "Merge them.")
    assert text == (
        "Review {{branch}}.\n\n## agent: bugs\nLook for bugs.\n\n"
        "## agent: tests x2\nFind gaps.\n\n## then\nMerge them."
    )
    made = parse(text)
    assert (made.preamble, made.then) == ("Review {{branch}}.", "Merge them.")
    assert made.agents == (
        prompts.Agent("bugs", "Look for bugs."),
        prompts.Agent("tests", "Find gaps.", 2),
    )
    # The job and what's then are both optional. An agent, and what it's for, aren't.
    assert prompts.swarm("", [prompts.Agent("one", "Go.")]) == "## agent: one\nGo."
    for task, crew, then, why in (
        ("Job.", [], "", "needs an agent"),
        ("Job.", [prompts.Agent("", "Go.")], "", "needs a name"),
        ("Job.", [prompts.Agent("tests x2", "Go.")], "", "ends in a count"),
        ("Job.", [prompts.Agent("idle", " ")], "", "Say what idle is for."),
        ("Job.", [prompts.Agent("a", "Go.\n## agent: b\nStop.")], "", "No line in it"),
        ("Job.", [prompts.Agent("a", "Go.")], "First.\n## then\nSecond.", "No line in it"),
    ):
        with pytest.raises(prompts.Unusable, match=why):
            prompts.swarm(task, crew, then)


def test_an_agent_can_say_what_runs_it_and_keeps_that_whatever_runs_the_swarm():
    text = prompts.swarm(
        "Job.",
        [
            prompts.Agent("bugs", "Find bugs.", model="sonnet", effort="low"),
            prompts.Agent("tests", "Model: opus\nis how it starts.", 2),
            prompts.Agent("docs", "Read.", effort="max"),
        ],
    )
    # What runs it is straight under its name, and a line apart from what it's for.
    assert text == (
        "Job.\n\n## agent: bugs\nmodel: sonnet\neffort: low\n\nFind bugs.\n\n"
        "## agent: tests x2\n\nModel: opus\nis how it starts.\n\n"
        "## agent: docs\neffort: max\n\nRead."
    )
    made = parse(text)
    assert [(a.name, a.model, a.effort, a.own) for a in made.agents] == [
        ("bugs", "sonnet", "low", "on Sonnet at low effort"),
        ("tests", "", "", ""),
        ("docs", "", "max", "at max effort"),
    ]
    assert made.agents[1].body == "Model: opus\nis how it starts."
    # Each is given its own, and the rest what the swarm is: yours for the once, or the file's.
    run = made.run({}, model="haiku")
    assert run.args == ("--model", "haiku", "--effort", "high")
    assert [run.given(i) for i in range(4)] == [
        ("--model", "sonnet", "--effort", "low"),
        ("--model", "haiku", "--effort", "high"),
        ("--model", "haiku", "--effort", "high"),
        ("--model", "haiku", "--effort", "max"),
    ]
    # One session is told which of its subagents to start on what.
    asked = run.orchestration
    assert "Where a name is followed by a model or an effort in brackets" in asked
    assert "## agent: bugs (on Sonnet at low effort)\n\nJob.\n\nFind bugs." in asked
    assert "## agent: tests 1\n\nJob." in asked and "## agent: docs (at max effort)\n\n" in asked
    # One that says what the swarm does has nothing of its own, and only what oo knows of
    # is read: the rest is what it's for.
    same = parse("---\nmodel: sonnet\n---\n## agent: a\nMODEL: Sonnet\neffort: huge\nGo.")
    assert same.agents == (prompts.Agent("a", "effort: huge\nGo.", model="sonnet"),)
    run = same.run({})
    assert run.each == () and run.given(0) == run.args == ("--model", "sonnet", "--effort", "high")
    assert "brackets" not in parse(TASK).run({"branch": "b"}).orchestration


def test_the_starters_are_prompts_and_a_swarm_that_say_where_theyre_sent(tmp_path):
    for draft in prompts.starters():
        prompts.save(draft, tmp_path)
    found = prompts.library(tmp_path)
    assert [(p.name, p.count) for p in found] == [
        ("address-threads", 1), ("check-ticket", 1), ("fix-checks", 1), ("review-pr", 1),
        ("self-review", 3), ("whats-changed", 1),
    ]  # fmt: skip
    assert all(p.send and p.model and p.effort for p in found)
    # Three of them are on the keys in an environment's overview, each with the blank for it.
    assert [(p.name, p.keys) for p in found if p.keys] == [
        ("address-threads", ("threads",)), ("check-ticket", ("ticket",)),
        ("fix-checks", ("checks",)),
    ]  # fmt: skip
    # The one on v keeps what it finds where oo copies it from.
    (check,) = [p for p in found if p.name == "check-ticket"]
    assert {"ticket", "ticket_url", "evidence"} <= {blank.name for blank in check.blanks}
    assert all(key in [blank.name for blank in p.blanks] for p in found for key in p.keys)


def written(root: Path, name: str) -> str:
    return (root / name).read_text()


def test_a_draft_is_what_a_file_says_and_makes_the_same_file_again(tmp_path):
    text = (
        "---\ntitle: Review a PR\nowner: sam\ndescription: read the diff\nsend: copy\n"
        "model: haiku\neffort: low\nargs: --verbose\nnot a setting\n---\n# A heading\n\n"
        "Review {{pr}}.\n"
    )
    (tmp_path / "review").mkdir()
    (tmp_path / "review" / "pr.md").write_text(text)
    (tmp_path / "notes.txt").write_text("# Not a title\n\nJot.\n")
    notes, review = prompts.library(tmp_path)
    draft = prompts.Draft.of(review)
    assert draft == prompts.Draft(
        name="review/pr",
        title="Review a PR",
        description="read the diff",
        send="copy",
        model="haiku",
        effort="low",
        args="--verbose",
        body="# A heading\n\nReview {{pr}}.",
        other=("owner: sam", "not a setting"),
    )
    # What oo reads comes first, and what it doesn't is kept as it was written.
    assert draft.text == (
        "---\ntitle: Review a PR\ndescription: read the diff\nsend: copy\nmodel: haiku\n"
        "effort: low\nargs: --verbose\nowner: sam\nnot a setting\n---\n# A heading\n\n"
        "Review {{pr}}.\n"
    )
    # A title that's only a heading, or the file's name, isn't one the file says.
    plain = prompts.Draft.of(notes)
    assert (plain.name, plain.title, plain.text) == ("notes.txt", "", "# Not a title\n\nJot.\n")
    # A body that opens like those lines is kept from being taken for them.
    ruled = prompts.Draft(name="ruled", body="---\nabove: the line\n---\nBelow it.")
    assert parse(ruled.text).body == ruled.body


def test_a_name_says_which_folder_and_what_kind_of_file():
    assert prompts.place("review/pr") == ("review/pr", ".md")
    assert prompts.place(" review / pr.md ") == ("review/pr", ".md")
    assert prompts.place("/standup.txt") == ("standup", ".txt")
    assert prompts.place("v1.2 notes") == ("v1.2 notes", ".md")
    for bad in ("", " / ", ".md", "review/.hidden", "../elsewhere", "a/../b"):
        with pytest.raises(prompts.Unusable):
            prompts.place(bad)


def test_saving_writes_the_file_and_making_its_folder(tmp_path):
    root = tmp_path / "lib"  # not there yet
    draft = prompts.Draft(name="review/pr", title="Review", body="\nReview {{pr}}.\n\n")
    saved = prompts.save(draft, root)
    assert (saved.name, saved.title, saved.path) == ("review/pr", "Review", root / "review/pr.md")
    assert written(root, "review/pr.md") == "---\ntitle: Review\n---\nReview {{pr}}.\n"
    assert [p.name for p in prompts.library(root)] == ["review/pr"]
    assert [p.name for p in root.rglob("*") if p.is_file()] == ["pr.md"]  # nothing left over


def test_saving_refuses_what_it_cant_keep(tmp_path):
    (tmp_path / "standup.txt").write_text("What changed?")
    for draft, why in (
        (prompts.Draft(name="", body="Go."), "needs a name"),
        (prompts.Draft(name="empty", body=" \n"), "nothing in it"),
        (prompts.Draft(name="standup", body="Go."), "already one called standup"),
        (prompts.Draft(name="standup.txt", body="Go."), "already one called standup"),
        (prompts.Draft(name="quoted", body="Go.", args="--model 'opus"), "never closed"),
        (prompts.Draft(name="standup.txt/inside", body="Go."), "Couldn't keep it"),
    ):
        with pytest.raises(prompts.Unusable, match=why):
            prompts.save(draft, tmp_path)
    assert written(tmp_path, "standup.txt") == "What changed?"
    assert [p.name for p in tmp_path.iterdir()] == ["standup.txt"]


def test_saving_a_change_replaces_the_file_and_a_new_name_moves_it(tmp_path):
    first = prompts.save(prompts.Draft(name="review/pr", body="Review."), tmp_path)
    same = prompts.save(prompts.Draft(name="review/pr", body="Review it."), tmp_path, first.path)
    assert same.path == first.path and written(tmp_path, "review/pr.md") == "Review it.\n"
    # Plain text now, somewhere else: the old file goes, and so does the folder it emptied.
    moved = prompts.save(prompts.Draft(name="pulls.txt", body="Review it."), tmp_path, same.path)
    assert moved.path == tmp_path / "pulls.txt"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["pulls.txt"]
    # The same name in other capitals is the same file where capitals don't count.
    again = prompts.save(prompts.Draft(name="Pulls.txt", body="Review it!"), tmp_path, moved.path)
    assert again.path.read_text() == "Review it!\n"
    assert len(prompts.library(tmp_path)) == 1


def test_removing_a_prompt_takes_its_empty_folders_with_it(tmp_path):
    for name in ("a/b/deep", "a/shallow", "top"):
        prompts.save(prompts.Draft(name=name, body="Go."), tmp_path)
    by_name = {p.name: p for p in prompts.library(tmp_path)}
    prompts.remove(by_name["a/b/deep"], tmp_path)
    assert not (tmp_path / "a" / "b").exists() and (tmp_path / "a" / "shallow.md").exists()
    prompts.remove(by_name["top"], tmp_path)
    prompts.remove(by_name["top"], tmp_path)  # already gone is gone
    assert tmp_path.exists() and [p.name for p in prompts.library(tmp_path)] == ["a/shallow"]


def test_a_copy_gets_a_name_nothing_has():
    assert prompts.spare("review/pr", {"review/pr"}) == "review/pr-copy"
    assert prompts.spare("standup.txt", {"standup", "Standup-Copy"}) == "standup-copy-2.txt"
