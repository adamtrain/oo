from __future__ import annotations

import json
import os
import time
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from conftest import raw_env

from oo import pet, store, tmux
from oo.envs import Env
from oo.stacks import Parted
from oo.store import Groups, Settings


@pytest.fixture(autouse=True)
def folder(monkeypatch, tmp_path):
    """oo's folder, somewhere of the test's own, and not yet made."""
    monkeypatch.setenv("OO_PROMPTS", str(tmp_path / "oo"))
    return tmp_path / "oo"


def envs(*branches: str) -> list[Env]:
    return [Env.from_json(raw_env(f"id-{b}", f"sam/{b}")) for b in branches]


def test_keeping_bk_signed_in_is_off_until_you_turn_it_on(folder):
    assert Settings.load() == Settings(keep_bk=False, follow=True)
    Settings(keep_bk=True, follow=False).save()
    kept = json.loads((folder / "settings.json").read_text())
    assert kept == {
        "keep_bk": True,
        "follow": False,
        "threads": "new",
        "blocking": ["branch-freshness"],
        "claude_args": "",
        "ticket_url": "",
        "messages": True,
        "gists": True,
        "zippy": "",
        "merged": True,
        "unstack": False,
        "pet": False,
        "auto_update": False,
        "update_method": "merge",
        "max_updates": 5,
    }
    assert Settings.load() == Settings(keep_bk=True, follow=False)
    # The messages agents send each other show under the list until you put them away.
    assert Settings.load().messages is True
    Settings(messages=False).save()
    assert Settings.load().messages is False
    # The checks that hold a merge up without being required are yours to name, or to clear.
    Settings(blocking=("lint", "deploy preview")).save()
    assert Settings.load().blocking == ("lint", "deploy preview")
    Settings(blocking=()).save()
    assert Settings.load().blocking == ()


def test_a_pet_is_kept_only_once_you_say_so_and_goes_when_you_stop(folder):
    assert Settings.load().pet is False and store.load_pet() is None
    Settings(pet=True).save()
    assert Settings.load().pet is True
    pip = pet.hatch(datetime(2026, 12, 1, tzinfo=UTC), "Bean")
    store.save_pet(pip)
    assert store.load_pet() == pip
    (folder / "pet.json").write_text("not a pet")
    assert store.load_pet() is None
    store.save_pet(None)
    assert not (folder / "pet.json").exists()
    store.save_pet(None)  # one that isn't there is none the worse


def test_merged_ones_show_in_stacks_and_stay_in_them_until_you_say_otherwise(folder):
    assert (Settings.load().merged, Settings.load().unstack) == (True, False)
    Settings(merged=False, unstack=True).save()
    assert (Settings.load().merged, Settings.load().unstack) == (False, True)


def test_what_is_to_be_stacked_again_is_kept_until_it_is(folder):
    at = datetime(2026, 12, 1, tzinfo=UTC)
    one = Parted(("acme", "widgets"), 50, (2, 3), at)
    other = Parted(("acme", "gadgets"), 50, (7, 8, 9), at, refused=2)
    assert store.load_parted() == []
    store.save_parted(one, over=True)  # one that isn't there is none the worse
    assert not folder.exists()
    store.save_parted(one)
    store.save_parted(other)
    assert store.load_parted() == [one, other]
    store.save_parted(replace(one, refused=1))
    assert store.load_parted() == [other, replace(one, refused=1)]
    store.save_parted(one, over=True)
    assert store.load_parted() == [other]
    store.save_parted(other, over=True)
    assert not (folder / "parted.json").exists()
    (folder / "parted.json").write_text('{"stacks": [{"repo": "x"}, 3]}')
    assert store.load_parted() == []


def test_unresolved_threads_flag_whats_new_to_you_until_you_choose_otherwise(folder):
    assert Settings.load().threads == "new" and not Settings.load().threads_block
    for choice in ("count", "block", "new"):
        Settings(threads=choice).save()
        assert Settings.load().threads == choice
    assert Settings(threads="block").threads_block
    # What was kept when there were only two to choose from still means what it did.
    store._write("settings.json", {"threads_block": True})
    assert Settings.load().threads == "block"
    store._write("settings.json", {"threads_block": False, "threads": "sometimes"})
    assert Settings.load().threads == "new"


def test_what_was_made_of_what_bots_said_is_kept(folder):
    assert store.load_judged("abc") == {}
    judged = {"C1": ("2026-09-30T09:00:00Z", True), "C2": ("2026-09-30T10:00:00Z", False)}
    store.save_judged(judged, "abc")
    assert store.load_judged("abc") == judged
    kept = json.loads((folder / "judged.json").read_text())
    # Which instructions Claude had is kept once, as a few characters, not with each comment.
    assert kept["asked"] == "abc"
    assert kept["comments"]["C2"] == {"written": "2026-09-30T10:00:00Z", "wants": False}
    # What was judged under other instructions is nothing, so it's all judged again.
    assert store.load_judged("xyz") == {}
    # What makes no sense is left out, not guessed at.
    odd = {"C1": {"written": "t", "wants": "yes"}, "C2": 3, "C3": {}}
    store._write("judged.json", {"asked": "abc", "comments": odd})
    assert store.load_judged("abc") == {}
    store._write("judged.json", {"asked": "abc", "comments": "none"})
    assert store.load_judged("abc") == {}


def test_the_gist_of_each_message_is_kept_under_the_instructions_it_was_written_with(folder):
    assert store.load_gists("abc") == {}
    gists = {"k1": ("2026-12-09T09:00:00+00:00", "Rebased; pages now.")}
    store.save_gists(gists, "abc")
    assert store.load_gists("abc") == gists
    assert json.loads((folder / "gists.json").read_text())["gists"]["k1"] == {
        "sent": "2026-12-09T09:00:00+00:00",
        "gist": "Rebased; pages now.",
    }
    assert store.load_gists("xyz") == {}
    store._write("gists.json", {"asked": "abc", "gists": {"k1": {"sent": 1}, "k2": 3}})
    assert store.load_gists("abc") == {}


def test_tidying_clears_only_what_a_cut_short_write_left_long_ago(folder):
    assert store.tidy() == 0  # with no folder yet, there's nothing to clear
    (folder / "review").mkdir(parents=True)
    long_ago = time.time() - 2 * 60 * 60
    left = [folder / ".settings.json.abcd1234", folder / "review" / ".ab12cd34.tmp"]
    kept = [
        folder / ".ran.json.wxyz5678",  # just now: a write may still be going
        folder / "settings.json",
        folder / "review" / "pr.md",
        folder / "review" / ".notes.tmp",  # hidden, but not oo's doing
        folder / ".gitignore",
    ]
    for path in (*left, *kept):
        path.write_text("x")
    for path in (*left, *kept[1:]):
        os.utime(path, (long_ago, long_ago))
    assert store.tidy() == 2
    assert not any(path.exists() for path in left) and all(path.exists() for path in kept)


def test_a_mangled_file_counts_as_empty(folder):
    folder.mkdir()
    (folder / "settings.json").write_text("{not json")
    (folder / "groups.json").write_text('["a list"]')
    assert Settings.load().keep_bk is False
    assert store.old_groups() == {}


def _env(id: str, group: str = "", name: str = "") -> Env:
    return replace(Env.from_json(raw_env(id, f"sam/{id}")), group=group, name=name)


def test_groups_are_read_off_what_ona_lists():
    groups = Groups()
    listed = [_env("a", "Server Driven Inventory"), _env("b"), _env("c", "Billing")]
    assert groups.take(listed) and not groups.take(listed)
    assert groups.names == ["Server Driven Inventory", "Billing"]
    assert groups.of == {"a": "Server Driven Inventory", "c": "Billing"}
    # A group stays listed once it's empty, to put things in, until it's deleted.
    assert groups.take([_env("a"), _env("b"), _env("c", "Billing")])
    assert groups.names == ["Server Driven Inventory", "Billing"] and groups.of == {"c": "Billing"}
    groups.remove("Server Driven Inventory")
    assert groups.names == ["Billing"]
    assert [name for name, _ in groups.sections(listed)] == ["Billing", None]


def test_a_group_chosen_here_stands_until_ona_lists_it_or_wont_have_it():
    groups = Groups()
    listed = [_env("a"), _env("b", "Billing")]
    groups.take(listed)
    groups.assign("a", " Stock / wip ")  # a slash would be taken for where its name starts
    groups.assign("b", None)
    assert groups.names == ["Billing", "Stock - wip"] and groups.of == {"a": "Stock - wip"}
    # Ona takes a moment to rename one, and what it lists meanwhile doesn't undo the choice.
    groups.take(listed)
    assert groups.of == {"a": "Stock - wip"}
    groups.take([_env("a", "Stock - wip"), _env("b")])
    assert groups.pending == {}
    # One Ona wouldn't rename goes back to what Ona has.
    groups.assign("a", "Billing")
    groups.settled("a")
    groups.take([_env("a", "Stock - wip"), _env("b")])
    assert groups.of == {"a": "Stock - wip"}


def test_renaming_or_deleting_a_group_stands_for_whats_in_it():
    groups = Groups()
    listed = [_env("a", "Billing"), _env("b", "Billing"), _env("c", "Stock")]
    groups.take(listed)
    assert not groups.rename("Billing", "Stock") and not groups.rename("Billing", " ")
    assert groups.rename("Billing", "Invoices")
    groups.take(listed)  # Ona still has the old name for a moment
    assert groups.names == ["Invoices", "Stock"]
    assert groups.of == {"a": "Invoices", "b": "Invoices", "c": "Stock"}
    groups.remove("Invoices")
    groups.take(listed)
    assert groups.names == ["Stock"] and groups.of == {"c": "Stock"}


def test_the_groups_an_earlier_oo_kept_here_are_there_to_move(folder):
    assert store.old_groups() == {}
    folder.mkdir()
    kept = [
        {"name": " Billing ", "environments": ["id-a", "id-b", 7]},
        {"name": "Stock/wip", "environments": ["id-c", "id-a"]},
        {"name": " ", "environments": ["id-d"]},
        "nonsense",
    ]
    (folder / "groups.json").write_text(json.dumps({"groups": kept}))
    assert store.old_groups() == {"id-a": "Billing", "id-b": "Billing", "id-c": "Stock-wip"}
    store.moved_groups()
    assert store.old_groups() == {} and (folder / "groups.moved.json").exists()


def test_an_environment_moves_between_groups_and_out_of_them():
    groups = Groups()
    groups.assign("id-a", "One")
    groups.assign("id-a", "Two")
    assert groups.of == {"id-a": "Two"} and groups.names == ["One", "Two"]
    groups.assign("id-a", None)
    assert groups.of == {} and groups.names == ["One", "Two"]  # an empty group is still a group


def test_renaming_and_removing_a_group():
    groups = Groups()
    groups.assign("id-a", "One")
    groups.assign("id-b", "Two")
    assert not groups.rename("One", "Two") and not groups.rename("One", "  ")
    assert not groups.rename("Nope", "Three")
    assert groups.rename("One", "First") and groups.of["id-a"] == "First"
    groups.remove("Two")
    assert groups.names == ["First"] and groups.of == {"id-a": "First"}
    groups.forget("id-a")
    assert groups.of == {}


def test_sections_are_each_group_a_to_z_then_the_rest():
    listed = envs("zed", "apple", "mango", "kiwi")
    groups = Groups()
    assert groups.sections(listed) == [(None, [listed[1], listed[3], listed[2], listed[0]])]
    groups.assign("id-zed", "beta")
    groups.assign("id-apple", "Alpha")
    groups.assign("id-mango", "beta")
    groups.assign("id-gone", "beta")  # one Ona no longer lists
    assert groups.sections(listed) == [
        ("Alpha", [listed[1]]),
        ("beta", [listed[2], listed[0]]),
        (None, [listed[3]]),
    ]
    groups.assign("id-kiwi", "Alpha")
    assert [name for name, _ in groups.sections(listed)] == ["Alpha", "beta"]
    groups.assign("id-x", "Empty")
    groups.assign("id-x", None)
    assert ("Empty", []) in groups.sections(listed)


def test_arguments_for_claude_code_are_kept_as_you_typed_them(folder):
    assert Settings.load().args == ()
    Settings(claude_args="--model 'my model' --verbose").save()
    kept = Settings.load()
    assert kept.claude_args == "--model 'my model' --verbose"
    assert kept.args == ("--model", "my model", "--verbose")
    # Ones that can't be made sense of are none, rather than a session that won't start.
    assert Settings(claude_args="--model 'opus").args == ()


def test_whats_run_in_the_background_is_remembered_with_what_it_came_to(folder):
    assert store.load_ran() == []
    (env,) = envs("busy")
    first = store.began("Self-review", env, agents=3)
    second = store.began("Standup", env)
    assert (first.env, first.env_id, first.state, first.agents) == (
        "sam/busy",
        "id-busy",
        "working",
        3,
    )
    first.tab = "agent-1"
    first.end(True, "## bugs\n\nNone.")
    store.save_ran([first, second])
    kept = json.loads((folder / "ran.json").read_text())["ran"]
    assert "tab" not in kept[0]  # where it was on the screen means nothing to the next oo
    done, cut = store.load_ran()
    assert (done.title, done.state, done.result, done.tab) == (
        "Self-review",
        "done",
        "## bugs\n\nNone.",
        "",
    )
    assert done.when is not None and done.ended >= done.started
    # What was still going when oo closed was cut short by that.
    assert (cut.title, cut.state, cut.result) == ("Standup", "cut short", "")
    second.end(False, "Not logged in")
    assert second.state == "failed"


def test_a_runs_evidence_folder_and_where_oo_copied_it_are_remembered(folder):
    (env,) = envs("busy")
    ran = store.began("Check against the ticket", env, evidence="/tmp/oo-evidence/20261204-a1")
    assert ran.evidence == "/tmp/oo-evidence/20261204-a1"
    dest = store.evidence_for(ran)
    assert dest.parent == folder / "evidence"
    assert dest.name.endswith("-sam-busy-20261204-a1")
    ran.end(True, "All passed.")
    ran.kept = str(dest)
    store.save_ran([ran])
    (kept,) = store.load_ran()
    assert (kept.evidence, kept.kept) == (ran.evidence, str(dest))


def test_only_the_latest_of_whats_been_run_is_kept_and_a_mangled_file_is_nothing(folder):
    (env,) = envs("busy")
    many = [store.began(f"Run {i}", env) for i in range(store.REMEMBERED + 5)]
    many[-1].end(True, "x" * (store.LONGEST + 10))
    store.save_ran(many)
    kept = store.load_ran()
    assert [ran.title for ran in kept][:: store.REMEMBERED - 1] == ["Run 5", f"Run {len(many) - 1}"]
    assert len(kept[-1].result) == store.LONGEST
    (folder / "ran.json").write_text('{"ran": [{"title": "half"}, "junk", 3]}')
    assert store.load_ran() == []


def test_updating_branches_is_off_and_by_merging_until_you_say_otherwise(folder):
    assert (Settings.load().auto_update, Settings.load().update_method) == (False, "merge")
    Settings(auto_update=True, update_method="rebase").save()
    assert Settings.load() == Settings(auto_update=True, update_method="rebase")
    # It stops after 5 running that didn't help, or however many you say. None is no limit.
    assert Settings.load().max_updates == 5
    Settings(max_updates=0).save()
    assert Settings.load().max_updates == 0
    for mangled in ("-1", "true", '"3"', "2.5"):
        (folder / "settings.json").write_text(f'{{"max_updates": {mangled}}}')
        assert Settings.load().max_updates == 5
    # Only the two ways GitHub has are taken: anything else is a merge.
    (folder / "settings.json").write_text('{"auto_update": "yes", "update_method": "squash"}')
    assert Settings.load() == Settings()


def test_pull_requests_left_out_of_updates_are_kept_by_address(folder):
    assert store.load_manual() == set()
    store.save_manual(
        {"https://github.com/acme/widgets/pull/7", "https://github.com/acme/api/pull/2"}
    )
    assert json.loads((folder / "manual.json").read_text()) == {
        "pulls": ["https://github.com/acme/api/pull/2", "https://github.com/acme/widgets/pull/7"]
    }
    assert store.load_manual() == {
        "https://github.com/acme/api/pull/2",
        "https://github.com/acme/widgets/pull/7",
    }


def test_what_each_pull_request_was_stacked_on_is_kept_by_address(folder):
    assert store.load_stacked() == {}
    url = "https://github.com/acme/widgets/pull/%d"
    store.save_stacked({url % 3: url % 2, url % 2: url % 1})
    assert store.load_stacked() == {url % 3: url % 2, url % 2: url % 1}
    (folder / "stacked.json").write_text('{"pulls": {"a": 7}}')
    assert store.load_stacked() == {}


def test_what_shutting_down_stopped_is_kept_until_oo_starts_up_again(folder):
    assert store.load_asleep() is None
    cut = tmux.Kept("oo-2", "Self-review", None, "working", "abc-2", ("--model", "opus"))
    record = store.asleep(
        [
            store.Slept("e-1", "sam/busy", [cut, tmux.Kept("oo-5", "Claude 5", session="abc-5")]),
            store.Slept("e-2", "sam/idle"),
        ]
    )
    assert record.sessions == 2 and record.when.tzinfo is not None
    store.save_asleep(record)
    kept = json.loads((folder / "asleep.json").read_text())
    assert kept["environments"][0] == {
        "id": "e-1",
        "name": "sam/busy",
        "sessions": [
            {
                "name": "oo-2",
                "label": "Self-review",
                "state": "working",
                "session": "abc-2",
                "args": ["--model", "opus"],
            },
            {"name": "oo-5", "label": "Claude 5", "state": "", "session": "abc-5", "args": []},
        ],
    }
    found = store.load_asleep()
    assert found == record and found.envs[0].sessions[0].cut
    # Started up again, there's nothing to keep.
    store.save_asleep(None)
    assert store.load_asleep() is None and not (folder / "asleep.json").exists()
    store.save_asleep(None)  # and nothing to remove twice


def test_the_sessions_last_heard_in_each_environment_are_kept_until_there_are_none(folder):
    assert store.load_left() == {}
    cut = tmux.Kept("oo-2", "Self-review", None, "working", "abc-2", ("--model", "opus"))
    left = {
        "e-1": store.Left("2026-09-30T08:00:00Z", [cut, tmux.Kept("oo-5", "Claude 5")]),
        "e-2": store.Left("2026-09-30T09:00:00Z"),  # with none, there's nothing to keep
    }
    store.save_left(left)
    kept = json.loads((folder / "sessions.json").read_text())
    assert kept == {
        "e-1": {
            "started": "2026-09-30T08:00:00Z",
            "sessions": [
                {
                    "name": "oo-2",
                    "label": "Self-review",
                    "state": "working",
                    "session": "abc-2",
                    "args": ["--model", "opus"],
                },
                {"name": "oo-5", "label": "Claude 5", "state": "", "session": "", "args": []},
            ],
        }
    }
    assert store.load_left() == {"e-1": left["e-1"]}
    # What can't be read is nothing, and what can is kept.
    kept["e-3"], kept["e-4"] = "?", {"started": 3, "sessions": [{"name": "oo-1"}, {}, "?"]}
    kept["e-5"] = {"started": "", "sessions": {"oo-1": {}}}
    (folder / "sessions.json").write_text(json.dumps(kept))
    assert store.load_left() == {
        "e-1": left["e-1"],
        "e-4": store.Left("", [tmux.Kept("oo-1", "oo-1")]),
    }
    store.save_left({})
    assert not (folder / "sessions.json").exists()


def test_a_mangled_record_of_shutting_down_keeps_what_can_be_made_of_it(folder):
    folder.mkdir()
    (folder / "asleep.json").write_text(
        json.dumps(
            {
                "at": "2026-12-02T23:10:00+00:00",
                "environments": [
                    {"id": "e-1", "sessions": [{"name": "oo-1", "state": "napping", "args": [1]}]},
                    {"name": "no id"},
                    "nonsense",
                ],
            }
        )
    )
    found = store.load_asleep()
    assert found is not None and found.when.hour == 23
    assert found.envs == [store.Slept("e-1", "e-1", [tmux.Kept("oo-1", "oo-1")])]
    # Without when it shut down, it didn't.
    (folder / "asleep.json").write_text(json.dumps({"environments": []}))
    assert store.load_asleep() is None
