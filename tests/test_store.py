from __future__ import annotations

import json

import pytest
from conftest import raw_env

from oo import store
from oo.envs import Env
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
        "auto_update": False,
        "update_method": "merge",
        "max_updates": 5,
    }
    assert Settings.load() == Settings(keep_bk=True, follow=False)
    # The checks that hold a merge up without being required are yours to name, or to clear.
    Settings(blocking=("lint", "deploy preview")).save()
    assert Settings.load().blocking == ("lint", "deploy preview")
    Settings(blocking=()).save()
    assert Settings.load().blocking == ()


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


def test_a_mangled_file_counts_as_empty(folder):
    folder.mkdir()
    (folder / "settings.json").write_text("{not json")
    (folder / "groups.json").write_text('["a list"]')
    assert Settings.load().keep_bk is False
    assert Groups.load().names == []


def test_groups_are_kept_by_environment_id(folder):
    groups = Groups()
    groups.assign("id-a", "Server Driven Inventory")
    groups.assign("id-b", " Server Driven Inventory ")
    groups.assign("id-c", "Billing")
    groups.save()
    assert json.loads((folder / "groups.json").read_text()) == {
        "groups": [
            {"name": "Server Driven Inventory", "environments": ["id-a", "id-b"]},
            {"name": "Billing", "environments": ["id-c"]},
        ]
    }
    again = Groups.load()
    assert again.names == ["Server Driven Inventory", "Billing"]
    assert again.of == {
        "id-a": "Server Driven Inventory",
        "id-b": "Server Driven Inventory",
        "id-c": "Billing",
    }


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
