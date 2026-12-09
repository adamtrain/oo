from __future__ import annotations

import subprocess

from conftest import raw_env

from oo import agents, tmux
from oo.envs import Env

ENVS = [
    Env.from_json(raw)
    for raw in (
        raw_env("11111111-aaaa", "sam/feat-10", "running"),
        raw_env("22222222-bbbb", "sam/feat-10-2", "running"),
        raw_env("33333333-cccc", "main", "running", name="FDE-120 planning"),
        raw_env("44444444-dddd", "main", "running"),
    )
]


def test_an_environment_goes_by_the_first_of_its_branch_name_and_id_that_means_only_it():
    by = [agents.address(env, ENVS, "sam/") for env in ENVS]
    # A branch another's begins with still means the one that's on exactly it.
    assert by == ["feat-10", "feat-10-2", "FDE-120 planning", "44444444"]


def test_which_environment_this_is_comes_from_ona(monkeypatch):
    assert agents.here(ENVS) is None
    monkeypatch.setenv("ONA_ID", "22222222-bbbb")
    assert agents.here(ENVS) is ENVS[1]
    monkeypatch.setenv("ONA_ID", "not-one-of-yours")
    assert agents.here(ENVS) is None


def test_which_session_this_is_comes_from_oos_own_tmux(monkeypatch):
    asked = []

    def run(command, **how):
        asked.append(command)
        return subprocess.CompletedProcess(command, 0, "oo-2|Fix the build\n", "")

    monkeypatch.setattr(subprocess, "run", run)
    # Outside tmux, or in a tmux that isn't oo's, there's no session of oo's to be.
    assert agents.session_here() == ("", "")
    monkeypatch.setenv("TMUX", "/tmp/tmux-1000/default,123,0")
    monkeypatch.setenv("TMUX_PANE", "%3")
    assert agents.session_here() == ("", "") and asked == []
    monkeypatch.setenv("TMUX", "/tmp/tmux-1000/oo,123,0")
    assert agents.session_here() == ("oo-2", "Fix the build")
    assert asked[0][:7] == ["tmux", "-S", "/tmp/tmux-1000/oo", "display-message", "-p", "-t", "%3"]


def test_a_message_says_who_its_from_who_else_got_it_and_how_to_answer():
    sender = agents.Sender("FDE-120 planning", "oo-1", "Plan the epic")
    assert agents.envelope(sender, "every agent in feat-10", "  The API changed.\n") == (
        "[oo message] From: FDE-120 planning, session oo-1 (Plan the epic). "
        "To: every agent in feat-10.\n\n"
        "The API changed.\n\n"
        "[To answer: oo send 'FDE-120 planning' -s oo-1 \"…\"   `oo guide` explains oo.]"
    )
    # One from outside any environment is the person's, and is answered to them.
    outside = agents.envelope(None, "you", "Hello.")
    assert outside.startswith("[oo message] From: oo on your person's own machine")
    assert outside.endswith('[To answer: oo send --person "…"   `oo guide` explains oo.]')
    # A branch needs no quotes to be one word of a command.
    assert agents.Sender("feat-10", "oo-2").answer == 'oo send feat-10 -s oo-2 "…"'


def test_a_message_can_be_taken_back_apart_into_who_its_from_who_its_to_and_what_it_says():
    sender = agents.Sender("FDE-120 planning", "oo-1", "Plan the epic (again)")
    body = "The API changed.\n\n[See the notes]. To: nobody.\n\n[And this]"
    read = agents.read(agents.envelope(sender, "every agent in feat-10", body))
    assert read == agents.Read(
        "FDE-120 planning", "oo-1", "Plan the epic (again)", "every agent in feat-10", body
    )
    assert read.by == "FDE-120 planning oo-1"
    # One from an environment, and no session in it.
    read = agents.read(agents.envelope(agents.Sender("feat-10"), agents.YOU, "Hello."))
    assert read == agents.Read("feat-10", "", "", "you", "Hello.") and read.by == "feat-10"
    # One from the person's own machine is from you.
    read = agents.read(agents.envelope(None, agents.EVERYONE, "Stop for the day."))
    assert (read.sender, read.by, read.to) == ("", "you", "every agent in every environment")
    assert read.body == "Stop for the day."
    # One a session wrote to its person.
    read = agents.read(agents.envelope(agents.Sender("feat-10", "oo-2"), agents.TO_PERSON, "Hi."))
    assert (read.by, read.to, read.body) == ("feat-10 oo-2", "your person", "Hi.")
    # What isn't a message isn't read as one.
    assert agents.read("Hello.") is None and agents.read("[oo message] From: nobody") is None


def test_an_inbox_is_what_a_session_has_had_and_then_whats_waiting_which_it_then_has(tmp_path):
    box = tmp_path / tmux.MAIL / "oo-1"
    (box / "seen").mkdir(parents=True)
    (box / "new").mkdir()
    for n in range(3):
        (box / "seen" / f"2026120{n + 1}T101500-1-1.msg").write_text(f"old {n}")
    (box / "new" / "20261209T090000-2-2.msg").write_text("waiting")
    (box / "new" / ".20261209T090001-3-3").write_text("half written")
    found = agents.inbox("oo-1", most=2, home=tmp_path)
    assert [(m.text, m.waiting) for m in found] == [
        ("old 1", False),
        ("old 2", False),
        ("waiting", True),
    ]
    assert found[0].when == "2026-12-02T10:15:00+00:00"
    # What was waiting has been had, and what's half written is left to be finished.
    again = agents.inbox("oo-1", most=1, home=tmp_path)
    assert [(m.text, m.waiting) for m in again] == [("waiting", False)]
    assert [path.name for path in (box / "new").iterdir()] == [".20261209T090001-3-3"]
    assert agents.inbox("oo-9", home=tmp_path) == []


def test_a_message_for_the_person_is_left_whole_beside_the_environments_other_mail(tmp_path):
    left = agents.leave_for_person("Done: the migration is in.", home=tmp_path)
    assert left.parent == tmp_path / ".oo" / "mail" / "person" / "seen"
    assert left.suffix == ".msg" and left.read_text() == "Done: the migration is in."
    assert [path.name for path in left.parent.iterdir()] == [left.name]  # nothing half-written
    # Its name says when, as a session's mail does, so a watch tells of it in its turn.
    told = tmux.mailed(f"MAIL|person|{left.stem}|RG9uZS4=")
    assert told == tmux.Mailed("person", left.stem, "Done.") and told.when is not None
    # And another, in the same second, is another.
    assert agents.leave_for_person("Again.", home=tmp_path) != left
