from __future__ import annotations

import json

import pytest
from conftest import raw_env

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
        "threads_block": False,
        "blocking": ["branch-freshness"],
    }
    assert Settings.load() == Settings(keep_bk=True, follow=False)
    # The checks that hold a merge up without being required are yours to name, or to clear.
    Settings(blocking=("lint", "deploy preview")).save()
    assert Settings.load().blocking == ("lint", "deploy preview")
    Settings(blocking=()).save()
    assert Settings.load().blocking == ()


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
