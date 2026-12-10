from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import raw_env
from typer.testing import CliRunner

from oo import agents, buildkite, claude, cli, github, ona, ssh, store, tmux, transcript, zippy
from oo.buildkite import BuildkiteError, Login
from oo.envs import Env, split_title
from oo.github import BranchStatus, GitHubError, PullRequest
from oo.ona import OnaError
from oo.projects import EnvClass, Project
from oo.tmux import Kept

RAW = [
    raw_env("11111111-aaaa", "sam/feat-10", "running", created="2026-09-20T00:00:00Z"),
    raw_env("22222222-bbbb", "sam/feat-10-2", changed=["src/a.py"]),
    raw_env("33333333-cccc", "sam/docs"),
]
FRANKFURT = EnvClass(id="c-fr", name="m7i.xlarge", runner="Frankfurt")
TOKYO = EnvClass(id="c-tk", name="m7i.xlarge", runner="Tokyo")
WIDGETS = Project(id="p-1", name="Widgets", class_ids=("c-tk", "c-fr"))


def in_the_new_one(script: str, timeout: str) -> tuple[str, ...]:
    """The ona command that runs `script` in the repo of the environment `oo new` makes."""
    where = ("--timeout", timeout, "--working-dir", "/workspaces/widgets")
    return ("environment", "exec", "99999999-new", *where, "--", script)


CREATE = ("environment", "create", "p-1", "--class-id", "c-fr")
PULL = in_the_new_one("git pull origin main", "600")
CHECK_OUT = in_the_new_one(cli.check_out_script("pr-123-branch"), "600")
INSTALL = in_the_new_one(cli.INSTALL_PESTERCHUM, "600")
TRUST = in_the_new_one(cli.TRUST, "120")
INSTALL_OO = in_the_new_one(cli.INSTALL_OO, "600")
CONNECT = ("environment", "ssh", "99999999-new")


class Called(Exception):
    """Stands in for exec, which would replace the test process."""


@pytest.fixture
def envs() -> list[Env]:
    return [Env.from_json(r) for r in RAW]


@pytest.fixture
def calls(monkeypatch, envs):
    """Fake ona and GitHub: canned answers, and a record of what we asked ona to do.

    It's a machine without bk, whatever this one has, so that no test hands on its token.
    """
    record: list[tuple[str, ...]] = []
    monkeypatch.setattr(cli, "_has", lambda tool: False)
    monkeypatch.setattr(buildkite, "login", signed_out)

    def replace_with(*args):
        record.append(args)
        raise Called

    def quietly(*args, failed, on_tick=None):
        record.append(args)
        if args[:2] == ("environment", "create"):
            name = args[args.index("--name") + 1] if "--name" in args else None
            envs.append(Env.from_json(raw_env("99999999-new", "main", "running", name=name)))
            return 3.0, "99999999-new\n"
        if args[:2] == ("environment", "update") and "--name" in args:
            if "wont" in args[-1]:
                raise OnaError(failed, detail="Ona says no.")
            group, name = split_title(args[-1])
            envs[:] = [replace(e, group=group, name=name) if e.id == args[2] else e for e in envs]
        return 3.0, ""

    monkeypatch.setattr(ona, "list_envs", lambda timeout=None: list(envs))
    monkeypatch.setattr(ona, "list_projects", lambda: [WIDGETS])
    monkeypatch.setattr(ona, "list_classes", lambda: [TOKYO, FRANKFURT])
    monkeypatch.setattr(ona, "replace_with", replace_with)
    monkeypatch.setattr(ona, "quietly", quietly)
    monkeypatch.setattr(ona, "run", lambda *args: record.append(args) or 0)
    monkeypatch.setattr(github, "lookup", lambda envs: {})
    monkeypatch.setattr(ssh, "configured", lambda env_id: True)
    monkeypatch.setattr(ssh, "replace_with_scp", lambda *args: replace_with("scp", *args))
    monkeypatch.setattr(claude, "check_installed", lambda: None)
    monkeypatch.setattr(claude, "set_up_host", lambda env_id, live_ids: ssh.host(env_id))
    monkeypatch.setattr(claude, "open_link", lambda url: record.append(("open", url)))
    monkeypatch.setenv("OO_BRANCH_PREFIX", "sam")
    return record


def oo(*args: str, input: str | None = None):
    return CliRunner().invoke(cli.app, list(args), input=input)


def test_lists_by_default(calls):
    result = oo()
    assert result.exit_code == 0
    assert "feat-10-2" in result.output
    assert "1 uncommitted" in result.output
    assert calls == []


def test_lists_pull_requests_and_unpushed_work(calls, monkeypatch):
    pr = PullRequest(number=42, state="merged", url="https://github.com/acme/widgets/pull/42")
    statuses = {
        "11111111-aaaa": BranchStatus(pr=pr, pushed=True),
        "22222222-bbbb": BranchStatus(pr=None, pushed=False),
    }
    monkeypatch.setattr(github, "lookup", lambda envs: statuses)
    result = oo()
    assert "#42 merged" in result.output
    assert "1 uncommitted, unpushed" in result.output


def test_lists_anyway_when_github_fails(calls, monkeypatch):
    def broken(envs):
        raise GitHubError("Bad credentials")

    monkeypatch.setattr(github, "lookup", broken)
    result = oo()
    assert result.exit_code == 0
    assert "Bad credentials" in result.output
    assert "feat-10-2" in result.output


def test_connects_by_short_branch(calls):
    result = oo("c", "feat-10")
    assert isinstance(result.exception, Called)
    assert calls == [("environment", "ssh", "11111111-aaaa")]


def test_passes_a_remote_command_through(calls):
    oo("c", "feat-10", "--", "git", "status", "-sb")
    assert calls == [("environment", "ssh", "11111111-aaaa", "--", "git", "status", "-sb")]


def test_all_runs_a_command_in_every_running_one_and_no_others(calls, envs):
    envs.append(Env.from_json(raw_env("44444444-dddd", "sam/billing", "running")))
    result = oo("c", "--all", "--", "uv", "tool", "install", "ruff")
    assert result.exit_code == 0
    assert "Running in sam/feat-10 · 1 of 2" in result.output
    assert "Ran it in sam/billing" in result.output
    assert calls == [
        ("environment", "ssh", "11111111-aaaa", "--", "uv", "tool", "install", "ruff"),
        ("environment", "ssh", "44444444-dddd", "--", "uv", "tool", "install", "ruff"),
    ]


def test_all_passes_a_one_word_command_through(calls):
    oo("c", "-a", "--", "pwd")
    assert calls == [("environment", "ssh", "11111111-aaaa", "--", "pwd")]


def test_all_carries_on_past_one_that_fails_then_says_so(calls, monkeypatch, envs):
    envs.append(Env.from_json(raw_env("44444444-dddd", "sam/billing", "running")))

    def run(*args):
        calls.append(args)
        return 127 if args[2] == "11111111-aaaa" else 0

    monkeypatch.setattr(ona, "run", run)
    result = oo("c", "--all", "--", "nope")
    assert result.exit_code == 1
    assert "It exited with 127 in sam/feat-10." in result.output
    assert "Ran it in sam/billing" in result.output
    assert "✗ It failed in sam/feat-10." in result.output
    assert [c[2] for c in calls] == ["11111111-aaaa", "44444444-dddd"]


def test_all_says_when_nothing_is_running(calls, envs):
    del envs[0]
    result = oo("c", "--all", "--", "pwd")
    assert result.exit_code == 0
    assert "Nothing is running." in result.output
    assert calls == []


def test_all_needs_a_command(calls):
    result = oo("c", "--all")
    assert result.exit_code == 1
    assert "it needs one" in result.output
    assert calls == []


def test_starts_a_stopped_one_quietly_before_connecting(calls):
    result = oo("c", "docs")
    assert "started in 3s" in result.output
    assert calls == [
        ("environment", "start", "33333333-cccc"),
        ("environment", "ssh", "33333333-cccc"),
    ]


def test_ona_failures_get_shown_nicely(calls, monkeypatch):
    def broken(*args, failed, on_tick=None):
        raise OnaError(failed, detail="not_found: environment not found", hint="- try again")

    monkeypatch.setattr(ona, "quietly", broken)
    result = oo("rm", "docs")
    assert result.exit_code == 1
    assert "✗ Ona couldn't delete sam/docs." in result.output
    assert "not_found: environment not found" in result.output
    assert "- try again" in result.output


def test_connect_with_no_branch_picks_the_only_running_one(calls):
    oo("c")
    assert calls == [("environment", "ssh", "11111111-aaaa")]


def test_picks_from_a_list_when_its_not_obvious(calls, monkeypatch, envs):
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    envs.pop(0)  # nothing running now
    result = oo("c", input="9\n2\n")
    assert "Which one?" in result.output
    assert calls[-1] == ("environment", "ssh", "33333333-cccc")


def test_ambiguous_branch_is_an_error(calls):
    result = oo("c", "feat")
    assert result.exit_code == 1
    assert "matches 2 environments" in result.output
    assert calls == []


def test_open_uses_the_editor_from_the_environment(calls, monkeypatch):
    monkeypatch.setenv("OO_EDITOR", "cursor")
    oo("open", "docs")
    assert calls[-1] == ("environment", "open", "33333333-cccc", "--start", "--editor", "cursor")


def test_claude_opens_the_only_running_one_in_the_desktop_app(calls):
    result = oo("claude")
    assert result.exit_code == 0
    link = "claude://code/new?ssh_host=11111111-aaaa.ona.environment&ssh_folder=%2Fworkspaces%2Fwidgets"
    assert calls == [("open", link)]


def test_claude_uses_the_environments_own_sshd_when_it_can(calls, monkeypatch):
    monkeypatch.setattr(claude, "set_up_host", lambda env_id, live_ids: f"{env_id}.claude.oo")
    result = oo("claude")
    assert result.exit_code == 0
    link = "claude://code/new?ssh_host=11111111-aaaa.claude.oo&ssh_folder=%2Fworkspaces%2Fwidgets"
    assert calls == [("open", link)]


def test_claude_falls_back_to_onas_host_and_says_why(calls, monkeypatch):
    def unavailable(env_id, live_ids):
        raise claude.ClaudeError("Nothing is listening on port 2222 in the environment.")

    monkeypatch.setattr(claude, "set_up_host", unavailable)
    result = oo("claude")
    assert result.exit_code == 0
    assert "Nothing is listening on port 2222" in result.output
    assert "Opening with Ona's own" in result.output
    assert calls[0][1].startswith("claude://code/new?ssh_host=11111111-aaaa.ona.environment")


def test_claude_starts_a_stopped_one_and_sets_up_ssh_first(calls, monkeypatch):
    answers = iter([False, True])
    monkeypatch.setattr(ssh, "configured", lambda env_id: next(answers))
    result = oo("claude", "docs")
    assert "Set up SSH for Ona environments" in result.output
    assert calls[0] == ("environment", "ssh-config")
    assert calls[1] == ("environment", "start", "33333333-cccc")
    assert calls[2][1].startswith("claude://code/new?ssh_host=33333333-cccc.ona.environment")


def test_claude_says_when_the_app_wont_open(calls, monkeypatch):
    def broken(url):
        raise claude.ClaudeError("Couldn't open the Claude desktop app.")

    monkeypatch.setattr(claude, "open_link", broken)
    result = oo("claude", "docs")
    assert result.exit_code == 1
    assert "Couldn't open the Claude desktop app." in result.output


def test_claude_checks_for_the_app_before_touching_the_environment(calls, monkeypatch):
    def missing():
        raise claude.ClaudeError("The Claude desktop app isn't installed.")

    monkeypatch.setattr(claude, "check_installed", missing)
    result = oo("claude", "docs")
    assert result.exit_code == 1
    assert "The Claude desktop app isn't installed." in result.output
    assert calls == []


def _ona_connections(path, *env_ids: str) -> None:
    configs = [{"id": i, "name": f"conn {i}", "sshHost": f"{i}.ona.environment"} for i in env_ids]
    path.write_text(json.dumps({"configs": configs, "trustedHosts": []}))


def _hosts_left(path) -> list[str]:
    return [c["sshHost"] for c in json.loads(path.read_text())["configs"]]


def _names(path) -> dict[str, str]:
    return {c["sshHost"]: c["name"] for c in json.loads(path.read_text())["configs"]}


def _unnamed(path, *hosts: str) -> None:
    configs = [{"id": h, "name": h, "sshHost": h} for h in hosts]
    path.write_text(json.dumps({"configs": configs, "trustedHosts": []}))


def test_claude_names_the_connection_after_the_branch(calls, ssh_configs):
    _unnamed(ssh_configs, "33333333-cccc.ona.environment")
    result = oo("claude", "docs")
    assert "Shows as docs in the app's SSH connections" in result.output
    assert _names(ssh_configs) == {"33333333-cccc.ona.environment": "docs"}
    assert calls[-1][0] == "open"


def test_claude_leaves_the_file_alone_before_the_app_has_connected(calls, ssh_configs):
    result = oo("claude", "docs")
    assert "Shows as" not in result.output
    assert not ssh_configs.exists()
    assert calls[-1][0] == "open"


def test_claude_names_the_connection_the_link_opens(calls, ssh_configs, monkeypatch):
    monkeypatch.setattr(claude, "set_up_host", lambda env_id, live_ids: f"{env_id}.claude.oo")
    _unnamed(ssh_configs, "33333333-cccc.ona.environment", "33333333-cccc.claude.oo")
    oo("claude", "docs")
    assert _names(ssh_configs) == {
        "33333333-cccc.ona.environment": "33333333-cccc.ona.environment",
        "33333333-cccc.claude.oo": "docs",
    }
    assert "ssh_host=33333333-cccc.claude.oo" in calls[-1][1]


def test_claude_label_option_renames_it(calls, ssh_configs):
    _ona_connections(ssh_configs, "33333333-cccc")
    oo("claude", "docs", "--label", "Docs refresh")
    assert _names(ssh_configs) == {"33333333-cccc.ona.environment": "Docs refresh"}


def test_claude_keeps_a_name_you_gave_it(calls, ssh_configs):
    _ona_connections(ssh_configs, "33333333-cccc")
    result = oo("claude", "docs")
    assert "Shows as" not in result.output
    assert _names(ssh_configs) == {"33333333-cccc.ona.environment": "conn 33333333-cccc"}


def test_claude_still_opens_when_it_cant_name_the_connection(calls, ssh_configs):
    ssh_configs.write_text("{not json")
    result = oo("claude", "docs")
    assert result.exit_code == 0
    assert "Couldn't name the connection" in result.output
    assert calls[-1][0] == "open"


def test_claude_clean_forgets_deleted_environments(calls, ssh_configs):
    _ona_connections(ssh_configs, "33333333-cccc", "gone-1")
    result = oo("claude", "--clean", "--yes")
    assert result.exit_code == 0
    assert "Removed conn gone-1 from the Claude desktop app" in result.output
    assert _hosts_left(ssh_configs) == ["33333333-cccc.ona.environment"]
    assert calls == []


def test_claude_clean_asks_first(calls, ssh_configs, monkeypatch):
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    _ona_connections(ssh_configs, "33333333-cccc", "gone-1")
    result = oo("claude", "--clean", input="y\n")
    assert "doesn't list 1 of the Claude desktop app's environments: conn gone-1" in result.output
    assert _hosts_left(ssh_configs) == ["33333333-cccc.ona.environment"]


def test_claude_clean_leaves_them_when_you_say_no(calls, ssh_configs, monkeypatch):
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    _ona_connections(ssh_configs, "33333333-cccc", "gone-1")
    before = ssh_configs.read_text()
    result = oo("claude", "--clean", input="n\n")
    assert "Cancelled" in result.output
    assert ssh_configs.read_text() == before


def test_claude_clean_wont_remove_without_asking(calls, ssh_configs):
    _ona_connections(ssh_configs, "gone-1")
    before = ssh_configs.read_text()
    result = oo("claude", "--clean")
    assert result.exit_code == 1
    assert "--yes" in result.output
    assert ssh_configs.read_text() == before


def test_claude_clean_tidies_stray_trusted_hosts_without_asking(calls, ssh_configs):
    ssh_configs.write_text(json.dumps({"configs": [], "trustedHosts": ["gone-1.ona.environment"]}))
    result = oo("claude", "--clean")
    assert result.exit_code == 0
    assert json.loads(ssh_configs.read_text())["trustedHosts"] == []


def test_claude_clean_stops_when_the_file_looks_wrong(calls, ssh_configs):
    ssh_configs.write_text(json.dumps({"configs": "nope"}))
    result = oo("claude", "--clean", "--yes")
    assert result.exit_code == 1
    assert "left it alone" in result.output


def test_claude_yes_goes_only_with_clean(calls):
    assert oo("claude", "docs", "--yes").exit_code == 1


def test_claude_clean_says_when_theres_nothing_to_do(calls, ssh_configs):
    _ona_connections(ssh_configs, "33333333-cccc")
    result = oo("claude", "--clean")
    assert "nothing left over" in result.output


def test_claude_clean_takes_no_branch_or_label(calls):
    assert oo("claude", "docs", "--clean").exit_code == 1
    assert oo("claude", "--clean", "--label", "x").exit_code == 1


def test_id_prints_just_the_id(calls):
    result = oo("id", "docs")
    assert result.stdout == "33333333-cccc\n"


def test_start_skips_running_ones(calls):
    oo("start", "feat-10", "docs")
    assert calls == [("environment", "start", "33333333-cccc", "--dont-wait")]


def test_stop_with_no_branch_stops_the_only_running_one(calls):
    oo("stop")
    assert calls == [("environment", "stop", "11111111-aaaa", "--dont-wait")]


def test_stop_skips_stopped_ones(calls):
    result = oo("stop", "docs")
    assert "already stopped" in result.output
    assert calls == []


def test_stop_with_several_running_asks_for_names(calls, envs):
    envs[:] = [Env.from_json(raw_env(f"{i}{i}", f"sam/b{i}", "running")) for i in range(2)]
    assert oo("stop").exit_code == 1
    oo("stop", "--all")
    assert calls == [("environment", "stop", "00", "11", "--dont-wait")]


def test_rm_deletes_without_asking(calls):
    result = oo("rm", "feat-10-2", "docs")
    assert result.exit_code == 0
    assert "Deleting sam/feat-10-2 and sam/docs in the background." in result.output
    assert calls == [("environment", "delete", "22222222-bbbb", "33333333-cccc", "--dont-wait")]


def test_rm_forgets_them_in_the_claude_app_too(calls, ssh_configs):
    _ona_connections(ssh_configs, "33333333-cccc", "11111111-aaaa")
    result = oo("rm", "docs")
    assert "Removed conn 33333333-cccc from the Claude desktop app" in result.output
    assert _hosts_left(ssh_configs) == ["11111111-aaaa.ona.environment"]


def test_rm_still_succeeds_when_the_claude_app_file_is_broken(calls, ssh_configs):
    ssh_configs.write_text("{not json")
    result = oo("rm", "docs")
    assert result.exit_code == 0
    assert "Couldn't tidy up the Claude desktop app." in result.output


TWINS = [
    raw_env("01a0-0000-aaaaaa", "sam/twin", "running", created="2026-09-28T10:00:00Z"),
    raw_env("01a0-0000-bbbbbb", "sam/twin", created="2026-09-29T10:00:00Z"),
]


def test_twins_without_a_terminal_are_an_error_listing_them(calls, envs):
    envs[:] = [Env.from_json(r) for r in TWINS]
    result = oo("rm", "twin")
    assert result.exit_code == 1
    assert "Pass one of the IDs above instead" in result.output
    assert "Created" in result.output
    assert "aaaaaa" in result.output and "bbbbbb" in result.output
    assert calls == []


@pytest.mark.parametrize("command", ["c", "rm", "stop"])
def test_twins_get_asked_about(calls, monkeypatch, envs, command):
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    envs[:] = [Env.from_json(r) for r in TWINS]
    result = oo(command, "twin", input="1\n")
    assert '"twin" matches 2 environments' in result.output
    assert "Which one?" in result.output
    assert calls[0][2] == "01a0-0000-aaaaaa"


def test_the_end_of_an_id_is_enough(calls, envs):
    envs[:] = [Env.from_json(r) for r in TWINS]
    oo("c", "bbbbbb")
    assert calls[-1] == ("environment", "ssh", "01a0-0000-bbbbbb")


def test_vague_names_get_asked_about_too(calls, monkeypatch):
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    oo("c", "feat", input="2\n")
    assert calls[-1] == ("environment", "ssh", "22222222-bbbb")


def test_new_reuses_your_latest_project_and_class_then_connects(calls):
    result = oo("new")
    assert "from Widgets" in result.output
    assert "m7i.xlarge in Frankfurt" in result.output
    assert calls == [CREATE, PULL, CONNECT]


def made_alongside_another(envs, printed: str):
    """A fake create, during which an `oo new` in another terminal makes a newer environment."""

    def quietly(*args, failed, on_tick=None):
        envs.append(Env.from_json(raw_env("99999999-new", "main", created="2026-10-01T00:00:00Z")))
        envs.append(
            Env.from_json(raw_env("88888888-rival", "main", created="2026-10-02T00:00:00Z"))
        )
        return 3.0, printed

    return quietly


def test_new_connects_to_its_own_environment_when_another_is_made_alongside(
    calls, monkeypatch, envs
):
    monkeypatch.setattr(ona, "quietly", made_alongside_another(envs, "99999999-new\n"))
    oo("new")
    assert calls == [("environment", "ssh", "99999999-new")]


def test_new_wont_guess_between_new_environments(calls, monkeypatch, envs):
    monkeypatch.setattr(ona, "quietly", made_alongside_another(envs, "Environment created\n"))
    result = oo("new")
    assert result.exit_code == 1
    assert "can't tell which environment is yours" in result.output
    assert calls == []


def test_new_takes_project_and_class_from_the_environment(calls, monkeypatch):
    monkeypatch.setenv("OO_PROJECT", "widgets")
    monkeypatch.setenv("OO_CLASS", "tokyo")
    oo("new")
    assert calls[0] == ("environment", "create", "p-1", "--class-id", "c-tk")


def test_new_names_the_environment(calls):
    oo("new", "--name", " login-fix ")
    assert calls[0] == ("environment", "create", "p-1", "--class-id", "c-fr", "--name", "login-fix")


@pytest.fixture
def gh_hosts(calls, monkeypatch, tmp_path):
    """A home folder with GitHub CLI logins in it, and a fake copy that records where they go."""
    monkeypatch.setenv("HOME", str(tmp_path))
    path = tmp_path / ".config" / "gh" / "hosts.yml"
    path.parent.mkdir(parents=True)
    path.write_text("github.com:\n    user: sam\n")
    monkeypatch.setattr(
        ssh, "put_in_home", lambda env_id, source, dest: calls.append(("put", env_id, source, dest))
    )
    return path


def test_new_copies_your_gh_logins_without_being_asked(calls, gh_hosts):
    oo("new")
    assert calls == [
        CREATE,
        ("put", "99999999-new", gh_hosts, ".config/gh/hosts.yml"),
        PULL,
        CONNECT,
    ]


def test_new_has_nothing_to_say_of_gh_logins_you_havent_got_unless_you_asked(calls):
    result = oo("new")
    assert "GitHub CLI logins" not in result.output and calls == [CREATE, PULL, CONNECT]


def test_new_copies_your_gh_logins_before_connecting(calls, gh_hosts):
    result = oo("new", "--gh-hosts")
    assert "Copied your GitHub CLI logins to ~/.config/gh/hosts.yml" in result.output
    assert calls == [
        CREATE,
        ("put", "99999999-new", gh_hosts, ".config/gh/hosts.yml"),
        PULL,
        CONNECT,
    ]


def test_new_copies_gh_logins_every_time_once_the_variable_is_set(calls, gh_hosts, monkeypatch):
    monkeypatch.setenv("OO_GH_HOSTS", "1")
    oo("new")
    assert calls[1][0] == "put"


def test_new_can_skip_copying_gh_logins_for_once(calls, gh_hosts, monkeypatch):
    monkeypatch.setenv("OO_GH_HOSTS", "1")
    oo("new", "--no-gh-hosts")
    assert calls == [CREATE, PULL, CONNECT]


def test_new_sets_up_ssh_before_copying_gh_logins(calls, gh_hosts, monkeypatch):
    answers = iter([False, True])
    monkeypatch.setattr(ssh, "configured", lambda env_id: next(answers))
    oo("new", "--gh-hosts")
    assert [c[:2] for c in calls[1:3]] == [("environment", "ssh-config"), ("put", "99999999-new")]


def test_new_connects_anyway_without_gh_logins_to_copy(calls, gh_hosts):
    gh_hosts.unlink()
    result = oo("new", "--gh-hosts")
    assert "No GitHub CLI logins to copy." in result.output
    assert calls == [CREATE, PULL, CONNECT]


def test_new_connects_anyway_when_gh_logins_wont_copy(calls, gh_hosts, monkeypatch):
    def put_in_home(env_id, source, dest):
        raise ssh.SshError("Couldn't write to the environment over SSH.", hint="Permission denied")

    monkeypatch.setattr(ssh, "put_in_home", put_in_home)
    result = oo("new", "--gh-hosts")
    assert "Couldn't copy your GitHub CLI logins." in result.output
    assert "Permission denied" in result.output
    assert calls == [CREATE, PULL, CONNECT]


def test_gh_hosts_copies_to_the_only_running_one(calls, gh_hosts):
    result = oo("gh-hosts")
    assert "Copied your GitHub CLI logins to sam/feat-10" in result.output
    assert calls == [("put", "11111111-aaaa", gh_hosts, ".config/gh/hosts.yml")]


def test_gh_hosts_starts_stopped_ones_you_name(calls, gh_hosts):
    result = oo("gh-hosts", "docs", "feat-10")
    assert "to sam/docs, started in 3s" in result.output
    assert calls == [
        ("environment", "start", "33333333-cccc"),
        ("put", "33333333-cccc", gh_hosts, ".config/gh/hosts.yml"),
        ("put", "11111111-aaaa", gh_hosts, ".config/gh/hosts.yml"),
    ]


def test_gh_hosts_all_copies_to_every_running_one_and_no_others(calls, gh_hosts, envs):
    envs.append(Env.from_json(raw_env("44444444-dddd", "sam/billing", "running")))
    result = oo("gh-hosts", "--all")
    assert result.exit_code == 0
    assert sorted(c[:2] for c in calls) == [("put", "11111111-aaaa"), ("put", "44444444-dddd")]


def test_gh_hosts_all_says_when_nothing_is_running(calls, gh_hosts, envs):
    del envs[0]
    result = oo("gh-hosts", "--all")
    assert "Nothing is running." in result.output
    assert calls == []


def test_gh_hosts_all_takes_no_branch(calls, gh_hosts):
    result = oo("gh-hosts", "--all", "docs")
    assert result.exit_code == 1
    assert calls == []


def test_gh_hosts_needs_logins_to_copy(calls, gh_hosts):
    gh_hosts.unlink()
    result = oo("gh-hosts", "--all")
    assert result.exit_code == 1
    assert "No GitHub CLI logins to copy." in result.output
    assert calls == []


def test_gh_hosts_carries_on_past_one_that_fails_then_says_so(calls, gh_hosts, monkeypatch, envs):
    envs.append(Env.from_json(raw_env("44444444-dddd", "sam/billing", "running")))

    def put_in_home(env_id, source, dest):
        if env_id == "11111111-aaaa":
            raise ssh.SshError("Couldn't write to the environment over SSH.", hint="Broken pipe")
        calls.append(("put", env_id))

    monkeypatch.setattr(ssh, "put_in_home", put_in_home)
    result = oo("gh-hosts", "--all")
    assert result.exit_code == 1
    assert "Couldn't copy your GitHub CLI logins to sam/feat-10." in result.output
    assert "Broken pipe" in result.output
    assert calls == [("put", "44444444-dddd")]


@pytest.fixture
def bk_token(calls, monkeypatch):
    """A Buildkite CLI token on this machine, and a fake sign-in that records where it goes."""
    login = Login("bkua_secret", "acme")
    monkeypatch.setattr(cli, "_has", lambda tool: True)
    monkeypatch.setattr(buildkite, "login", lambda: login)
    monkeypatch.setattr(
        buildkite, "sign_in", lambda env_id, login: calls.append(("sign-in", env_id, login.org))
    )
    return login


def signed_out():
    raise BuildkiteError("bk has no token to give.", hint="run `bk auth login` to authenticate")


def test_new_copies_your_bk_token_without_being_asked(calls, bk_token):
    oo("new")
    assert calls == [CREATE, ("sign-in", "99999999-new", "acme"), PULL, CONNECT]


@pytest.mark.parametrize("has_bk", [False, True], ids=["no bk", "a bk that's signed out"])
def test_new_has_nothing_to_say_of_a_bk_token_you_havent_got_unless_you_asked(
    calls, monkeypatch, has_bk
):
    monkeypatch.setattr(cli, "_has", lambda tool: has_bk)
    result = oo("new", "-t", "none")
    assert result.exit_code == 0 and "Buildkite" not in result.output
    assert calls == [CREATE, PULL]


def test_new_copies_your_bk_token_before_connecting(calls, bk_token):
    result = oo("new", "--bk-token")
    assert "Copied your Buildkite CLI token for acme" in result.output
    assert "bkua_secret" not in result.output
    assert calls == [CREATE, ("sign-in", "99999999-new", "acme"), PULL, CONNECT]


def test_new_says_when_the_bk_token_it_copied_expires(calls, bk_token, monkeypatch):
    monkeypatch.setattr(Login, "expiry", lambda self: "expires in 8h")
    result = oo("new", "--bk-token")
    assert "Copied your Buildkite CLI token for acme, expires in 8h" in result.output


def test_new_copies_the_bk_token_every_time_once_the_variable_is_set(calls, bk_token, monkeypatch):
    monkeypatch.setenv("OO_BK_TOKEN", "1")
    oo("new")
    assert calls[1][0] == "sign-in"


def test_new_can_skip_copying_the_bk_token_for_once(calls, bk_token, monkeypatch):
    monkeypatch.setenv("OO_BK_TOKEN", "1")
    oo("new", "--no-bk-token")
    assert calls == [CREATE, PULL, CONNECT]


def test_new_copies_gh_logins_and_the_bk_token_together(calls, gh_hosts, bk_token):
    oo("new", "--gh-hosts", "--bk-token")
    assert [c[0] for c in calls[1:3]] == ["put", "sign-in"]


def test_new_signs_gh_and_bk_in_for_an_agent_made_from_inside_an_environment(
    box, gh_hosts, bk_token, monkeypatch
):
    # The variables that turned these on are in your shell's profile, which isn't there.
    monkeypatch.setenv("ONA_ID", "11111111-aaaa")
    monkeypatch.setenv("OO_ONA_TOKEN", "a-token")
    result = oo("new", "--run", "Fix the build.")
    assert result.exit_code == 0
    copies = [("put", "99999999-new", gh_hosts, ".config/gh/hosts.yml")]
    copies += [("sign-in", "99999999-new", "acme")]
    assert box.calls == [CREATE, *copies, PULL, INSTALL_OO, TRUST]


def test_new_can_leave_out_both_sign_ins(calls, gh_hosts, bk_token):
    assert oo("new", "-t", "none", "--no-gh-hosts", "--no-bk-token").exit_code == 0
    assert calls == [CREATE, PULL]


def test_new_leaves_out_both_sign_ins_every_time_once_the_variables_say_so(
    calls, gh_hosts, bk_token, monkeypatch
):
    monkeypatch.setenv("OO_GH_HOSTS", "0")
    monkeypatch.setenv("OO_BK_TOKEN", "0")
    assert oo("new", "-t", "none").exit_code == 0
    assert calls == [CREATE, PULL]


def test_new_sets_up_ssh_before_copying_the_bk_token(calls, bk_token, monkeypatch):
    answers = iter([False, True])
    monkeypatch.setattr(ssh, "configured", lambda env_id: next(answers))
    oo("new", "--bk-token")
    assert [c[:2] for c in calls[1:3]] == [
        ("environment", "ssh-config"),
        ("sign-in", "99999999-new"),
    ]


def test_new_connects_anyway_without_a_bk_token_to_copy(calls, bk_token, monkeypatch):
    monkeypatch.setattr(buildkite, "login", signed_out)
    result = oo("new", "--bk-token")
    assert "No Buildkite CLI token to copy. bk has no token to give." in result.output
    assert "bk auth login" in result.output
    assert calls == [CREATE, PULL, CONNECT]


def test_new_connects_anyway_when_the_bk_token_wont_copy(calls, bk_token, monkeypatch):
    def sign_in(env_id, login):
        raise ssh.SshError("bk wouldn't sign in there.", hint="bk isn't installed there.")

    monkeypatch.setattr(buildkite, "sign_in", sign_in)
    result = oo("new", "--bk-token")
    assert "Couldn't copy your Buildkite CLI token. bk wouldn't sign in there." in result.output
    assert "bk isn't installed there." in result.output
    assert calls == [CREATE, PULL, CONNECT]


def test_bk_token_copies_to_the_only_running_one(calls, bk_token):
    result = oo("bk-token")
    assert "Copied your Buildkite CLI token to sam/feat-10" in result.output
    assert "bkua_secret" not in result.output
    assert calls == [("sign-in", "11111111-aaaa", "acme")]


def test_bk_token_says_when_the_token_expires(calls, bk_token, monkeypatch):
    monkeypatch.setattr(Login, "expiry", lambda self: "expires in 8h")
    result = oo("bk-token", "docs")
    assert "to sam/docs, started in 3s, expires in 8h" in result.output


def test_bk_token_starts_stopped_ones_you_name(calls, bk_token):
    oo("bk-token", "docs", "feat-10")
    assert calls == [
        ("environment", "start", "33333333-cccc"),
        ("sign-in", "33333333-cccc", "acme"),
        ("sign-in", "11111111-aaaa", "acme"),
    ]


def test_bk_token_all_asks_bk_once_for_every_running_one(calls, bk_token, monkeypatch, envs):
    envs.append(Env.from_json(raw_env("44444444-dddd", "sam/billing", "running")))
    asked = []
    monkeypatch.setattr(buildkite, "login", lambda: asked.append(1) or bk_token)
    result = oo("bk-token", "--all")
    assert result.exit_code == 0
    assert asked == [1]
    assert sorted(c[:2] for c in calls) == [
        ("sign-in", "11111111-aaaa"),
        ("sign-in", "44444444-dddd"),
    ]


def test_bk_token_all_says_when_nothing_is_running(calls, bk_token, monkeypatch, envs):
    del envs[0]
    monkeypatch.setattr(buildkite, "login", signed_out)
    result = oo("bk-token", "--all")
    assert result.exit_code == 0
    assert "Nothing is running." in result.output
    assert calls == []


def test_bk_token_all_takes_no_branch(calls, bk_token):
    result = oo("bk-token", "--all", "docs")
    assert result.exit_code == 1
    assert calls == []


def test_bk_token_needs_a_token_to_copy(calls, bk_token, monkeypatch):
    monkeypatch.setattr(buildkite, "login", signed_out)
    result = oo("bk-token", "docs")
    assert result.exit_code == 1
    assert "No Buildkite CLI token to copy." in result.output
    assert "bk auth login" in result.output
    assert calls == []


def test_bk_token_carries_on_past_one_that_fails_then_says_so(calls, bk_token, monkeypatch, envs):
    envs.append(Env.from_json(raw_env("44444444-dddd", "sam/billing", "running")))

    def sign_in(env_id, login):
        if env_id == "11111111-aaaa":
            raise ssh.SshError("bk wouldn't sign in there.", hint="bk isn't installed there.")
        calls.append(("sign-in", env_id))

    monkeypatch.setattr(buildkite, "sign_in", sign_in)
    result = oo("bk-token", "--all")
    assert result.exit_code == 1
    assert "Couldn't copy your Buildkite CLI token to sam/feat-10." in result.output
    assert "bk isn't installed there." in result.output
    assert calls == [("sign-in", "44444444-dddd")]


def test_new_refuses_names_ona_wont_take(calls):
    result = oo("new", "-n", "x" * 81)
    assert result.exit_code == 1
    assert "up to 80 characters" in result.output
    assert calls == []


def test_new_complains_about_unknown_classes(calls):
    result = oo("new", "--class", "mars")
    assert result.exit_code == 1
    assert "m7i.xlarge in Tokyo, m7i.xlarge in Frankfurt" in result.output
    assert calls == []


def failing(calls, monkeypatch, script: str, detail: str, times: int = 99):
    """Make running `script` in the new environment fail, saying `detail`, the first `times`."""
    fake = ona.quietly
    left = [times]

    def quietly(*args, failed, on_tick=None):
        if args[:2] == ("environment", "exec") and args[-1] == script and left[0]:
            left[0] -= 1
            calls.append(args)
            raise OnaError(failed, detail=detail)
        return fake(*args, failed=failed, on_tick=on_tick)

    monkeypatch.setattr(ona, "quietly", quietly)


def test_new_pulls_main_in_every_environment_before_anything_else(calls):
    result = oo("new", "-t", "open,ssh")
    assert "Setting up main · created in 3s" in result.output
    assert "✓ Ran git pull origin main in 3s" in result.output
    assert calls[:2] == [CREATE, PULL]


def test_new_carries_on_when_the_pull_fails(calls, monkeypatch):
    failing(calls, monkeypatch, cli.PULL, "fatal: couldn't find remote ref main")
    result = oo("new")
    assert isinstance(result.exception, Called)
    assert "git pull origin main failed in the environment" in result.output
    assert "couldn't find remote ref main" in result.output
    assert "Ran git pull" not in result.output
    assert calls == [CREATE, PULL, CONNECT]


def test_new_leaves_pesterchum_out_unless_asked(calls):
    result = oo("new")
    assert "pesterchum" not in result.output
    assert calls == [CREATE, PULL, CONNECT]


def test_new_installs_pesterchum_once_its_pulled(calls):
    result = oo("new", "--pesterchum")
    assert "✓ Installed pesterchum in 3s" in result.output
    assert calls == [CREATE, PULL, INSTALL, CONNECT]


def test_new_installs_pesterchum_every_time_once_the_variable_is_set(calls, monkeypatch):
    monkeypatch.setenv("OO_PESTERCHUM", "1")
    oo("new")
    assert calls == [CREATE, PULL, INSTALL, CONNECT]


def test_new_can_skip_installing_pesterchum_for_once(calls, monkeypatch):
    monkeypatch.setenv("OO_PESTERCHUM", "1")
    oo("new", "--no-pesterchum")
    assert calls == [CREATE, PULL, CONNECT]


def test_new_connects_anyway_when_pesterchum_wont_install(calls, monkeypatch):
    failing(calls, monkeypatch, cli.INSTALL_PESTERCHUM, "sh: 1: uv: not found")
    result = oo("new", "--pesterchum")
    assert isinstance(result.exception, Called)
    assert "Couldn't install pesterchum in the environment" in result.output
    assert "uv: not found" in result.output
    assert "Installed pesterchum" not in result.output
    assert calls == [CREATE, PULL, INSTALL, CONNECT]


def test_new_installs_pesterchum_even_when_the_pull_fails(calls, monkeypatch):
    failing(calls, monkeypatch, cli.PULL, "fatal: couldn't find remote ref main")
    result = oo("new", "--pesterchum")
    assert "✓ Installed pesterchum" in result.output
    assert calls == [CREATE, PULL, INSTALL, CONNECT]


def test_new_leaves_whether_claude_code_trusts_the_repo_to_you_unless_asked(calls):
    result = oo("new")
    assert "trust" not in result.output
    assert calls == [CREATE, PULL, CONNECT]


def test_new_has_claude_code_trust_the_repo_before_checking_out_a_branch(calls):
    result = oo("new", "--pesterchum", "--trust", "-b", "pr-123-branch")
    assert "✓ Had Claude Code trust the repo" in result.output
    assert calls == [CREATE, PULL, INSTALL, TRUST, CHECK_OUT, CONNECT]


def test_new_has_claude_code_trust_the_repo_every_time_once_the_variable_is_set(calls, monkeypatch):
    monkeypatch.setenv("OO_TRUST", "1")
    oo("new")
    assert calls == [CREATE, PULL, TRUST, CONNECT]


def test_new_can_leave_it_to_you_for_once(calls, monkeypatch):
    monkeypatch.setenv("OO_TRUST", "1")
    oo("new", "--no-trust")
    assert calls == [CREATE, PULL, CONNECT]


def test_new_connects_anyway_when_claude_code_cant_be_had_to_trust_the_repo(calls, monkeypatch):
    failing(calls, monkeypatch, cli.TRUST, "sh: 1: jq: not found")
    result = oo("new", "--trust")
    assert isinstance(result.exception, Called)
    assert "Couldn't have Claude Code trust the repo in the environment" in result.output
    assert "jq: not found" in result.output
    assert "Had Claude Code trust" not in result.output
    assert calls == [CREATE, PULL, TRUST, CONNECT]


def trusting(home, repo, token: str = "") -> None:
    """Run what has Claude Code trust a repo, in `repo`, as someone whose home is `home`.

    `token` is where the token that signs Claude Code in is to be found: "here", in the
    shell it's run in, "login", in a login shell alone, or nowhere.
    """
    # The login shell is one of the test's own, so this machine's has no say in it.
    tools = home / "bin"
    tools.mkdir(exist_ok=True)
    bash = tools / "bash"
    bash.write_text(f"#!/bin/sh\nexit {0 if token == 'login' else 1}\n")
    bash.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CODE_OAUTH_TOKEN"}
    env |= {"HOME": str(home), "PATH": f"{tools}{os.pathsep}{env['PATH']}"}
    if token == "here":
        env["CLAUDE_CODE_OAUTH_TOKEN"] = "not-a-real-one"
    subprocess.run(["sh", "-c", cli.TRUST], cwd=repo, env=env, check=True)


@pytest.fixture
def folders(tmp_path):
    home, repo = tmp_path / "home", tmp_path / "repo"
    home.mkdir()
    repo.mkdir()
    return home, repo


def test_what_has_claude_code_trust_a_repo_is_its_own_note_of_it_and_nothing_else(folders):
    home, repo = folders
    (home / ".claude.json").write_text('{"userID": "u", "projects": {"/other": {"a": 1}}}')
    trusting(home, repo)
    trusting(home, repo)
    assert json.loads((home / ".claude.json").read_text()) == {
        "userID": "u",
        "projects": {"/other": {"a": 1}, str(repo.resolve()): {"hasTrustDialogAccepted": True}},
    }
    # A repo that sets up no MCP servers has none to turn on.
    assert not (repo / ".claude").exists()


@pytest.mark.parametrize("token", ["here", "login"])
def test_where_your_token_signs_claude_code_in_its_first_run_screens_are_skipped(folders, token):
    home, repo = folders
    # Without the token they're how you get to sign in, so they're left to come up.
    trusting(home, repo)
    assert "hasCompletedOnboarding" not in json.loads((home / ".claude.json").read_text())
    trusting(home, repo, token)
    assert json.loads((home / ".claude.json").read_text()) == {
        "projects": {str(repo.resolve()): {"hasTrustDialogAccepted": True}},
        "hasCompletedOnboarding": True,
    }


def test_it_turns_on_the_mcp_servers_the_repo_sets_up_but_for_ones_youve_turned_off(folders):
    home, repo = folders
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    (repo / ".mcp.json").write_text('{"mcpServers": {"guru": {}, "ESLint": {}, "datetime": {}}}')
    (repo / ".claude").mkdir()
    local = repo / ".claude" / "settings.local.json"
    local.write_text('{"disabledMcpjsonServers": ["datetime"], "theme": "dark"}')
    trusting(home, repo)
    trusting(home, repo)
    assert json.loads(local.read_text()) == {
        "disabledMcpjsonServers": ["datetime"],
        "theme": "dark",
        "enabledMcpjsonServers": ["ESLint", "guru"],
    }
    # It's your answer on this machine, not the repo's to commit.
    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True, check=True
    )
    assert status.stdout.split() == ["??", ".mcp.json"]


def test_new_installs_pesterchum_before_checking_out_a_branch(calls):
    oo("new", "--pesterchum", "-b", "pr-123-branch")
    assert calls == [CREATE, PULL, INSTALL, CHECK_OUT, CONNECT]


@pytest.mark.parametrize("flag", ["-b", "--branch"])
def test_new_branch_checks_out_once_its_set_up(calls, flag):
    result = oo("new", flag, "pr-123-branch")
    assert isinstance(result.exception, Called)
    assert "Checking out" in result.output
    assert "as a new branch" not in result.output
    assert calls == [CREATE, PULL, CHECK_OUT, CONNECT]


def test_new_branch_says_when_it_started_a_new_one(calls, monkeypatch):
    fake = ona.quietly

    def quietly(*args, failed, on_tick=None):
        took, output = fake(*args, failed=failed, on_tick=on_tick)
        return took, "Switched to a new branch\noo: new branch\n" if args == CHECK_OUT else output

    monkeypatch.setattr(ona, "quietly", quietly)
    result = oo("new", "-b", "pr-123-branch")
    assert "Started pr-123-branch as a new branch" in result.output
    assert calls == [CREATE, PULL, CHECK_OUT, CONNECT]


def test_new_branch_stays_put_when_the_pull_fails(calls, monkeypatch):
    failing(calls, monkeypatch, cli.PULL, "fatal: couldn't find remote ref main")
    result = oo("new", "-b", "pr-123-branch")
    assert isinstance(result.exception, Called)
    assert "rather than checking out pr-123-branch" in result.output
    assert calls == [CREATE, PULL, CONNECT]


def test_new_carries_on_when_the_checkout_fails(calls, monkeypatch):
    failing(calls, monkeypatch, CHECK_OUT[-1], "error: Your local changes would be overwritten")
    result = oo("new", "-b", "pr-123-branch")
    assert isinstance(result.exception, Called)
    assert "Ona couldn't check out pr-123-branch." in result.output
    assert "local changes would be overwritten" in result.output
    assert calls == [CREATE, PULL, CHECK_OUT, CONNECT]


def test_check_out_script_takes_githubs_branch_or_starts_a_new_one():
    script = cli.check_out_script("adam/fde-123")
    assert "git ls-remote --exit-code --heads origin refs/heads/adam/fde-123" in script
    assert "0) git fetch origin adam/fde-123:refs/remotes/origin/adam/fde-123 &&" in script
    assert "2) git switch -c adam/fde-123 && echo 'oo: new branch' ;;" in script


def test_check_out_script_quotes_what_the_shell_would_read():
    assert "git switch -c 'x;reboot'" in cli.check_out_script("x;reboot")
    assert "--no-track origin/'y;halt'" in cli.check_out_script("x", "y;halt")


def git(where, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=where,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def test_a_new_branch_can_start_from_another_on_github_without_following_it(tmp_path):
    origin, work, clone = tmp_path / "origin.git", tmp_path / "work", tmp_path / "clone"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "init", "-q", "-b", "main", str(work))
    git(work, "commit", "-q", "--allow-empty", "-m", "first")
    git(work, "switch", "-q", "-c", "sam/fde-1")
    git(work, "commit", "-q", "--allow-empty", "-m", "the one under it")
    git(work, "push", "-q", str(origin), "main", "sam/fde-1")
    under = git(work, "rev-parse", "HEAD")
    # An environment's clone has main alone, and is on it.
    git(tmp_path, "clone", "-q", "--single-branch", "-b", "main", str(origin), str(clone))

    def check_out(*branches: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["sh", "-c", cli.check_out_script(*branches)], cwd=clone, capture_output=True, text=True
        )

    done = check_out("sam/fde-2", "sam/fde-1")
    assert done.returncode == 0 and cli.NEW_BRANCH in done.stdout, done.stderr
    assert git(clone, "branch", "--show-current") == "sam/fde-2"
    assert git(clone, "rev-parse", "HEAD") == under
    # It doesn't follow the one under it, so a push from it can't be taken for that one's.
    assert git(clone, "for-each-ref", "--format=%(upstream)", "refs/heads/sam/fde-2") == ""
    # One GitHub hasn't got can't be started from, and nothing is switched to.
    git(clone, "switch", "-q", "main")
    done = check_out("sam/fde-3", "sam/nowhere")
    assert done.returncode != 0 and "sam/nowhere" in done.stderr
    assert git(clone, "branch", "--show-current") == "main"


def stacking(monkeypatch, on: tuple[str, ...], prints: str) -> None:
    """Have the checkout `on` in the new environment print `prints`."""
    fake = ona.quietly

    def quietly(*args, failed, on_tick=None):
        took, output = fake(*args, failed=failed, on_tick=on_tick)
        return took, prints if args == on else output

    monkeypatch.setattr(ona, "quietly", quietly)


STACKED = in_the_new_one(cli.check_out_script("sam/fde-2", "sam/fde-1"), "600")
NEW_ONE = ("99999999-new", "/workspaces/widgets")


def test_new_sets_up_an_agent_on_a_branch_stacked_on_another_in_one_go(box, monkeypatch):
    stacking(monkeypatch, STACKED, "oo: new branch\n")
    result = oo("new", "-b", "sam/fde-2", "--on", "sam/fde-1", "--run", "Build the API.")
    said = " ".join(result.output.split())
    assert result.exit_code == 0, said
    # It has oo to answer with and nothing to stop at, and nobody is connected to it.
    assert box.calls == [CREATE, PULL, INSTALL_OO, TRUST, STACKED]
    assert "Started sam/fde-2 as a new branch from sam/fde-1" in said
    assert box.started == [(*NEW_ONE, "oo-1", "Claude 1", "Build the API.", ())]
    assert "Started Claude 1 in sam/fde-2 oo-1" in said
    assert result.stdout == "99999999-new\n"


def test_new_reads_what_to_run_from_stdin_and_starts_from_main_without_on(box):
    result = oo("new", "--run", "-", input="Fix the build.\nThen say so.\n")
    assert result.exit_code == 0
    assert box.calls == [CREATE, PULL, INSTALL_OO, TRUST]
    assert box.started == [(*NEW_ONE, "oo-1", "Claude 1", "Fix the build.\nThen say so.", ())]


def test_new_can_run_an_agent_and_connect_you_to_the_environment_too(box):
    result = oo("new", "--run", "Fix the build.", "-t", "ssh")
    assert isinstance(result.exception, Called)
    assert len(box.started) == 1 and box.calls[-1] == CONNECT


def test_new_starts_no_agent_in_an_environment_that_isnt_on_its_branch(box, monkeypatch):
    failing(box.calls, monkeypatch, STACKED[-1], "fatal: couldn't find remote ref sam/fde-1")
    result = oo("new", "-b", "sam/fde-2", "--on", "sam/fde-1", "--run", "Build the API.")
    said = " ".join(result.output.split())
    assert result.exit_code == 1 and box.started == []
    assert "couldn't find remote ref sam/fde-1" in said
    assert "but didn't start a session in it, as it isn't on sam/fde-2" in said


def test_new_says_so_when_the_branch_is_on_github_already_and_so_not_started_from_on(box):
    result = oo("new", "-b", "sam/fde-2", "--on", "sam/fde-1", "-t", "none")
    said = " ".join(result.output.split())
    assert result.exit_code == 0
    assert "GitHub has sam/fde-2 already, so it's as it is there, not started from" in said


def test_new_says_what_the_agent_it_started_is_stopped_at(box):
    box.begins = False
    box.screens = {"oo-1": " Select login method:"}
    result = oo("new", "--run", "Fix the build.")
    said = " ".join(result.output.split())
    assert result.exit_code == 0
    assert "Claude 1 hasn't begun on it. Claude Code there isn't signed in" in said


@pytest.mark.parametrize(
    ("args", "says"),
    [
        (("--on", "sam/fde-1"), "--on is the branch a new one starts from, so it needs --branch"),
        (("-b", "sam/fde-2", "--on", "a b"), "'a b' can't be a branch name"),
    ],
)
def test_new_refuses_a_branch_to_start_from_it_cant_use_before_creating(calls, args, says):
    result = oo("new", *args)
    assert result.exit_code == 1 and calls == []
    assert says in " ".join(result.output.split())


@pytest.mark.parametrize("branch", ["", "-x", "a b"])
def test_new_refuses_bad_branches_before_creating(calls, branch):
    result = oo("new", "-b", branch)
    assert result.exit_code == 1
    assert "can't be a branch name" in result.output
    assert calls == []


NEW_LINK = (
    "claude://code/new?ssh_host=99999999-new.ona.environment&ssh_folder=%2Fworkspaces%2Fwidgets"
)


@pytest.mark.parametrize(
    "then", [["-t", "open", "-t", "ssh"], ["-t", "ssh,open"], ["--then", "SSH, open"]]
)
def test_new_then_opens_the_editor_before_connecting(calls, monkeypatch, then):
    monkeypatch.delenv("OO_EDITOR", raising=False)
    result = oo("new", *then)
    assert isinstance(result.exception, Called)
    assert calls == [CREATE, PULL, ("environment", "open", "99999999-new"), CONNECT]


def test_new_then_open_uses_the_editor_you_name(calls, monkeypatch):
    monkeypatch.setenv("OO_EDITOR", "vscode")
    oo("new", "-t", "open", "-e", "cursor")
    assert calls[-1] == ("environment", "open", "99999999-new", "--editor", "cursor")


def test_new_then_open_uses_oo_editor(calls, monkeypatch):
    monkeypatch.setenv("OO_EDITOR", "cursor")
    result = oo("new", "-t", "open")
    assert result.exit_code == 0
    assert calls == [
        CREATE,
        PULL,
        ("environment", "open", "99999999-new", "--editor", "cursor"),
    ]


def test_new_then_does_each_step_once(calls, monkeypatch):
    monkeypatch.delenv("OO_EDITOR", raising=False)
    oo("new", "-t", "open", "-t", "open,open")
    assert calls == [CREATE, PULL, ("environment", "open", "99999999-new")]


def test_new_then_claude_opens_the_desktop_app_and_doesnt_connect(calls):
    result = oo("new", "-t", "claude")
    assert result.exit_code == 0
    assert "Opening in Claude" in result.output
    assert calls == [CREATE, PULL, ("open", NEW_LINK)]


def test_new_then_none_only_creates(calls):
    result = oo("new", "-t", "none")
    assert result.exit_code == 0
    assert "Created main" in result.output
    assert calls == [CREATE, PULL]


@pytest.mark.parametrize(
    ("then", "says"),
    [
        (["-t", "none", "-t", "ssh"], "--then none can't go with other steps."),
        (["-t", "none,open"], "--then none can't go with other steps."),
        (["-t", "vim"], "oo new can't --then vim."),
    ],
)
def test_new_then_refuses_bad_steps_before_creating(calls, then, says):
    result = oo("new", *then)
    assert result.exit_code == 1
    assert says in result.output
    assert calls == []


def test_new_then_claude_checks_for_the_app_before_creating(calls, monkeypatch):
    def missing():
        raise claude.ClaudeError("The Claude desktop app isn't installed.")

    monkeypatch.setattr(claude, "check_installed", missing)
    result = oo("new", "-t", "claude")
    assert result.exit_code == 1
    assert "isn't installed" in result.output
    assert calls == []


def test_new_carries_on_when_the_editor_wont_open(calls, monkeypatch):
    monkeypatch.delenv("OO_EDITOR", raising=False)
    fake = ona.quietly

    def quietly(*args, failed, on_tick=None):
        if args[:2] == ("environment", "open"):
            raise OnaError(failed, detail="no editor found")
        return fake(*args, failed=failed, on_tick=on_tick)

    monkeypatch.setattr(ona, "quietly", quietly)
    result = oo("new", "-t", "open,claude,ssh")
    assert "Ona couldn't open your editor." in result.output
    assert "no editor found" in result.output
    assert calls == [CREATE, PULL, ("open", NEW_LINK), CONNECT]


def test_new_carries_on_when_the_claude_app_wont_open(calls, monkeypatch):
    def broken(url):
        raise claude.ClaudeError("Couldn't open the Claude desktop app.")

    monkeypatch.setattr(claude, "open_link", broken)
    result = oo("new", "-t", "claude", "-t", "ssh")
    assert "Couldn't open the Claude desktop app." in result.output
    assert calls == [CREATE, PULL, CONNECT]


def test_complete_then_offers_the_steps_after_a_comma():
    assert cli._complete_then("o") == ["open"]
    assert cli._complete_then("open,s") == ["open,ssh"]


def test_start_and_stop_say_what_they_did(calls):
    assert "Starting sam/docs in the background." in oo("start", "docs").output
    assert "Stopped sam/feat-10 in 3s" in oo("stop", "feat-10", "--wait").output


def test_cp_copies_into_the_repo(calls):
    result = oo("cp", "notes.md", "dist", "feat-10:")
    assert "Copying to sam/feat-10" in result.output
    assert calls == [
        (
            "scp",
            "-O",
            "-r",
            "--",
            "notes.md",
            "dist",
            "11111111-aaaa.ona.environment:/workspaces/widgets",
        )
    ]


def test_cp_copies_out_starting_stopped_ones(calls):
    result = oo("cp", "docs:out/a.csv", "docs:/tmp/b.csv", ".")
    assert "Copying from sam/docs · started in 3s" in result.output
    host = "33333333-cccc.ona.environment"
    assert calls == [
        ("environment", "start", "33333333-cccc"),
        (
            "scp",
            "-O",
            "-r",
            "--",
            f"{host}:/workspaces/widgets/out/a.csv",
            f"{host}:/tmp/b.csv",
            ".",
        ),
    ]


def test_cp_with_no_branch_uses_the_only_running_one(calls):
    oo("cp", ":~/.bashrc", "./odd:name")
    assert calls == [
        ("scp", "-O", "-r", "--", "11111111-aaaa.ona.environment:~/.bashrc", "./odd:name")
    ]


def test_cp_sets_up_ssh_the_first_time(calls, monkeypatch):
    answers = iter([False, True])
    monkeypatch.setattr(ssh, "configured", lambda env_id: next(answers))
    result = oo("cp", "notes.md", "feat-10:")
    assert "Set up SSH for Ona environments" in result.output
    assert calls[0] == ("environment", "ssh-config")
    assert calls[1][0] == "scp"


@pytest.mark.parametrize(
    "args",
    [
        ["notes.md"],
        ["notes.md", "elsewhere.md"],
        ["feat-10:a", "docs:"],
        ["feat-10:a", "local.md", "."],
        ["feat-10:a", "docs:b", "."],
    ],
)
def test_cp_refuses_what_it_cant_do(calls, args):
    result = oo("cp", *args)
    assert result.exit_code == 1
    assert calls == []


def test_rm_wait_sees_a_delete_through_when_ona_gives_up_at_the_stop(calls, monkeypatch, envs):
    def stops(*args, failed, on_tick=None):
        calls.append(args)
        envs.pop(0)
        raise OnaError(failed, detail="environment has unexpectedly stopped")

    monkeypatch.setattr(ona, "quietly", stops)
    result = oo("rm", "feat-10", "--wait")
    assert result.exit_code == 0
    assert "Deleted sam/feat-10" in result.output
    assert calls == [("environment", "delete", "11111111-aaaa")]


def test_rm_wait_still_fails_on_real_errors(calls, monkeypatch):
    def broken(*args, failed, on_tick=None):
        raise OnaError(failed, detail="permission denied")

    monkeypatch.setattr(ona, "quietly", broken)
    result = oo("rm", "feat-10", "--wait")
    assert result.exit_code == 1
    assert "permission denied" in result.output


# Driving sessions from outside oo ui: listing them, starting one, telling one, reading one.


class Box:
    """The sessions in each environment, standing in for tmux there, and what was asked of it."""

    def __init__(self):
        self.sessions = {
            "11111111-aaaa": [
                Kept("oo-1", "Claude 1", state="working", session="abc-1"),
                Kept("oo-2", "Self-review", state="idle", session="abc-2"),
            ]
        }
        self.started: list[tuple] = []
        self.told: list[tuple] = []
        self.posted: list[tuple] = []
        self.senders: list[str] = []  # the environment each was sent from, by its ID
        self.calls: list[tuple[str, ...]] = []  # what Ona was asked to do
        self.starts = True  # whether Claude Code stays up once it's started
        self.begins = True  # whether it then gets as far as starting its conversation
        self.screens: dict[str, str] = {}  # what's on a session's screen, by its name
        self.comes = tmux.SENT  # what telling a session comes to


@pytest.fixture
def box(monkeypatch, tmp_path, calls):
    monkeypatch.setenv("OO_PROMPTS", str(tmp_path / "oo"))
    box = Box()
    box.calls = calls

    def start(env_id, checkout, name, label, prompt="", args=()):
        box.started.append((env_id, checkout, name, label, prompt, tuple(args)))
        if box.starts:
            state = "working" if box.begins else ""
            box.sessions.setdefault(env_id, []).append(Kept(name, label, state=state))
        return list(box.sessions.get(env_id, []))

    def tell(env_id, name, said, wait=0, whatever=False):
        box.told.append((env_id, name, said, wait, whatever))
        return box.comes

    monkeypatch.setattr(github, "lookup", lambda envs, **how: {})
    monkeypatch.setattr(tmux, "sessions", lambda env_id: list(box.sessions.get(env_id, [])))
    monkeypatch.setattr(tmux, "start", start)
    monkeypatch.setattr(
        tmux,
        "screens",
        lambda env_id, names, timeout=30: {name: box.screens.get(name, "") for name in names},
    )
    monkeypatch.setattr(cli.time, "sleep", lambda seconds: None)

    def post(env_id, said, *, only="", skip="", sender=""):
        box.posted.append((env_id, said, only, skip))
        box.senders.append(sender)
        how = {"idle": tmux.TYPED_IN, "working": tmux.QUEUED, "": tmux.UNKNOWN}
        return [
            tmux.Posted(kept.name, how[kept.state], kept.label)
            for kept in box.sessions.get(env_id, [])
            if kept.name != skip and only in ("", kept.name)
        ]

    monkeypatch.setattr(tmux, "tell", tell)
    monkeypatch.setattr(tmux, "post", post)
    monkeypatch.setattr(transcript, "said", lambda env_id, session: f"What {session} said.")
    return box


def test_oo_is_you_wherever_it_has_your_ona_token(calls, monkeypatch):
    # An environment's own ona is signed in as the environment, and lists only itself.
    monkeypatch.setenv("OO_ONA_TOKEN", " a-token\n")
    assert oo("id", "docs").exit_code == 0
    assert os.environ["ONA_TOKEN"] == "a-token"


def test_oo_leaves_ona_as_it_is_without_a_token_of_yours(calls, monkeypatch):
    monkeypatch.delenv("ONA_ID", raising=False)
    assert oo("id", "docs").exit_code == 0
    assert "ONA_TOKEN" not in os.environ


def test_in_an_environment_oo_asks_a_login_shell_for_a_token_its_session_predates(
    calls, monkeypatch, tmp_path
):
    """Ona tells shells that log in of a secret, in a script they read. A session from before
    the secret was made has no variable for it, and its oo still finds it."""
    monkeypatch.setenv("ONA_ID", "11111111-aaaa")
    monkeypatch.setenv("HOME", str(tmp_path))
    # No shell here has anything to say of a token: oo is left as the environment's own ona.
    assert oo("id", "docs").exit_code == 0
    assert "ONA_TOKEN" not in os.environ
    # One that says other things first, as shells do, and then has the token.
    says = "echo Welcome back.\nexport OO_ONA_TOKEN=a-token-from-the-profile\n"
    (tmp_path / ".bash_profile").write_text(says)
    assert oo("id", "docs").exit_code == 0
    assert os.environ["ONA_TOKEN"] == "a-token-from-the-profile"
    # Outside any environment, nothing is asked.
    monkeypatch.delenv("ONA_TOKEN")
    monkeypatch.delenv("ONA_ID")
    assert oo("id", "docs").exit_code == 0
    assert "ONA_TOKEN" not in os.environ


OUTSIDE = "[oo message] From: oo on your person's own machine, outside any environment. To: "


def test_send_gives_every_session_in_an_environment_a_message(box):
    result = oo("send", "feat-10", "The API changed.", "--json")
    assert result.exit_code == 0, result.output
    [(env_id, said, only, skip)] = box.posted
    assert (env_id, only, skip) == ("11111111-aaaa", "", "")
    assert said.startswith(OUTSIDE + "every agent in feat-10.\n\nThe API changed.\n\n[")
    assert json.loads(result.stdout) == [
        {
            "environment": "feat-10",
            "branch": "sam/feat-10",
            "session": "oo-1",
            "label": "Claude 1",
            "delivery": "queued",
        },
        {
            "environment": "feat-10",
            "branch": "sam/feat-10",
            "session": "oo-2",
            "label": "Self-review",
            "delivery": "typed",
        },
    ]
    said = " ".join(result.stderr.split())
    assert "✓ feat-10 oo-1 (Claude 1): queued: it'll have it within a step or two" in said
    assert "✓ feat-10 oo-2 (Self-review): typed at its prompt" in said


def test_send_can_be_for_one_session_and_read_from_stdin(box):
    result = oo("send", "feat-10", "-", "-s", "self-review", input="Line one.\nLine two.\n")
    assert result.exit_code == 0, result.output
    [(_, said, only, _)] = box.posted
    assert only == "oo-2"
    assert said.startswith(OUTSIDE + "you.\n\nLine one.\nLine two.\n\n[")


def test_send_to_a_branch_is_for_every_environment_on_exactly_it(box, monkeypatch):
    box.sessions["22222222-bbbb"] = [Kept("oo-1", "Docs", state="idle")]
    result = oo("send", "--branch", "feat-10", "Rebase, please.")
    assert result.exit_code == 0, result.output
    # feat-10-2 is another branch, and what's on it isn't asked.
    [(env_id, said, _, _)] = box.posted
    assert env_id == "11111111-aaaa"
    assert said.startswith(OUTSIDE + "every agent on the branch sam/feat-10.")
    assert oo("send", "--branch", "feat", "Rebase, please.").exit_code == 1


def test_send_to_everyone_is_for_every_environment_thats_running(box):
    result = oo("send", "--all", "main is broken.")
    assert result.exit_code == 0, result.output
    # The other two are stopped, so nothing is running in them to be sent anything.
    assert [(env_id, skip) for env_id, _, _, skip in box.posted] == [("11111111-aaaa", "")]
    assert box.posted[0][1].startswith(OUTSIDE + "every agent in every environment.")


def test_a_session_that_sends_says_who_it_is_and_isnt_sent_its_own_message(box, monkeypatch):
    monkeypatch.setenv("ONA_ID", "11111111-aaaa")
    monkeypatch.setattr(agents, "session_here", lambda: ("oo-1", "Claude 1"))
    result = oo("send", "--all", "main is broken.")
    assert result.exit_code == 0, result.output
    [(_, said, _, skip)] = box.posted
    assert skip == "oo-1"
    # Which environment it's from goes with it, as an ID, which renaming it doesn't change.
    assert box.senders == ["11111111-aaaa"]
    assert said.startswith("[oo message] From: feat-10, session oo-1 (Claude 1). To: every agent")
    assert said.endswith('[To answer: oo send feat-10 -s oo-1 "…"   `oo guide` explains oo.]')
    assert "oo-1" not in result.stderr and "oo-2" in result.stderr


def test_a_session_writes_to_its_person_with_person_and_its_left_for_their_oo_ui(
    box, monkeypatch, tmp_path
):
    monkeypatch.setenv("ONA_ID", "11111111-aaaa")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(agents, "session_here", lambda: ("oo-1", "Claude 1"))
    result = oo("send", "--person", "I'm well. The build is green.", "--json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == [{"to": "person", "delivery": "left"}]
    assert "Left for your person" in result.stderr
    # Nothing is sent anywhere: it's left in this environment, where their oo ui looks.
    assert box.posted == []
    [left] = (tmp_path / ".oo" / "mail" / "person" / "seen").iterdir()
    assert left.read_text() == (
        "[oo message] From: feat-10, session oo-1 (Claude 1). To: your person.\n\n"
        "I'm well. The build is green.\n\n"
        '[To answer: oo send feat-10 -s oo-1 "…"   `oo guide` explains oo.]'
    )


def test_person_is_for_a_session_in_an_environment_and_nobody_else(box, monkeypatch, tmp_path):
    monkeypatch.delenv("ONA_ID", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    result = oo("send", "--person", "Hello.")
    assert result.exit_code == 1
    assert "--person is how a session in an environment writes to you" in result.output
    assert not (tmp_path / ".oo").exists()


TAKES_JUST_THE_MESSAGE = "--branch, --group, --all and --person each take just the message"


@pytest.mark.parametrize(
    ("args", "says"),
    [
        (["feat-10"], "Say who it's for, and then the message."),
        (["--all", "feat-10", "Hello."], TAKES_JUST_THE_MESSAGE),
        (["--all", "-s", "oo-1", "Hello."], TAKES_JUST_THE_MESSAGE),
        (["--all", "--branch", "main", "Hello."], TAKES_JUST_THE_MESSAGE),
        (["--all", "--person", "Hello."], TAKES_JUST_THE_MESSAGE),
        (["feat-10", "  "], "There's nothing to send."),
        (["feat-10", "x" * 8001], "That's 8,001 characters, and a message can be 8,000."),
        (["docs", "Hello."], "Nothing it's for is running"),
    ],
)
def test_send_says_whats_wrong_with_what_it_was_given(box, args, says):
    result = oo("send", *args)
    assert result.exit_code == 1
    assert says in " ".join(result.output.split())
    assert box.posted == []


def test_send_fails_when_nobody_got_it(box):
    box.sessions["11111111-aaaa"] = [Kept("oo-1", "An earlier oo's")]
    result = oo("send", "feat-10", "Hello.")
    assert result.exit_code == 1
    said = " ".join(result.output.split())
    assert "feat-10 oo-1 (An earlier oo's): not reached: it hasn't begun, or oo can't tell" in said
    assert "Nobody got it." in said
    box.sessions["11111111-aaaa"] = []
    assert "There's no session there to get it." in oo("send", "feat-10", "Hello.").output


def test_me_is_the_environment_and_session_oo_is_run_in(box, monkeypatch):
    outside = oo("me")
    assert outside.exit_code == 1 and "This isn't one of your environments" in outside.output
    assert json.loads(oo("me", "--json").stdout) is None
    monkeypatch.setenv("ONA_ID", "11111111-aaaa")
    monkeypatch.setattr(agents, "session_here", lambda: ("oo-2", "Self-review"))
    result = oo("me")
    assert result.exit_code == 0
    assert result.stdout == "feat-10, session oo-2 (Self-review)\n"
    assert 'Others answer you with: oo send feat-10 -s oo-2 "…"' in result.stderr
    assert json.loads(oo("me", "--json").stdout) == {
        "environment": "feat-10",
        "branch": "sam/feat-10",
        "name": "",
        "group": None,
        "session": "oo-2",
        "label": "Self-review",
    }


def test_inbox_prints_what_a_session_has_been_sent(box, monkeypatch, tmp_path):
    assert "isn't run in a session oo started" in oo("inbox").output
    monkeypatch.setattr(agents, "session_here", lambda: ("oo-2", "Self-review"))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert "No messages yet." in oo("inbox").output
    mail = tmp_path / tmux.MAIL / "oo-2"
    (mail / "seen").mkdir(parents=True)
    (mail / "new").mkdir()
    (mail / "seen" / "20261209T090000-1-1.msg").write_text("First.")
    (mail / "new" / "20261209T100000-2-2.msg").write_text("Second.")
    assert oo("inbox").stdout == "First.\n\nSecond.\n"
    assert json.loads(oo("inbox", "--json", "-n", "1").stdout) == [
        {"received": "2026-12-09T10:00:00+00:00", "new": False, "message": "Second."}
    ]


def test_the_guide_is_for_a_session_and_names_only_commands_oo_has():
    result = oo("guide")
    assert result.exit_code == 0 and result.stdout.startswith("oo, for agents\n")
    has = {command.name or command.callback.__name__ for command in cli.app.registered_commands}
    named = set(re.findall(r"^  oo ([a-z]+)", result.stdout, flags=re.M))
    assert {"me", "ls", "sessions", "send", "new", "run", "said", "tell", "stop"} <= named
    assert named <= has
    # Every command a session may run unasked is in it, and is one oo has.
    assert set(tmux.MAY) <= has and set(tmux.MAY) - {"guide", "inbox"} <= named
    # The top of oo's own help sends a session there.
    assert "oo guide" in " ".join(oo("--help").output.split())


def test_new_installs_oo_when_asked(calls):
    result = oo("new", "--oo", "--trust")
    assert "✓ Installed oo in 3s" in result.output
    assert calls == [CREATE, PULL, INSTALL_OO, TRUST, CONNECT]


def test_new_connects_anyway_when_oo_wont_install(calls, monkeypatch):
    failing(calls, monkeypatch, cli.INSTALL_OO, "sh: 1: uv: not found")
    result = oo("new", "--oo")
    assert "Couldn't install oo in the environment" in result.output
    assert "Installed oo" not in result.output
    assert calls == [CREATE, PULL, INSTALL_OO, CONNECT]


def _install_where(
    tmp_path, tools: dict[str, str], shell: str = cli.INSTALL_OO, **more: str
) -> subprocess.CompletedProcess[str]:
    """Run the shell that installs oo with only `tools` to find, each a script of that name,
    and a home of its own. `more` is anything else in its surroundings."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True)
    for name, script in tools.items():
        (bin_dir / name).write_text(f"#!/bin/sh\n{script}\n")
        (bin_dir / name).chmod(0o755)
    env = {"PATH": str(bin_dir), "HOME": str(tmp_path), **more}
    return subprocess.run(
        ["/bin/sh", "-c", shell], capture_output=True, text=True, env=env, timeout=30
    )


# What stands in for uv's installer: it puts a uv under home that notes what it's asked.
PUTS_UV_IN = """\
/bin/mkdir -p "$HOME/.local/bin"
/bin/cat > "$HOME/.local/bin/uv" <<'UV'
#!/bin/sh
echo "$*" >> "$HOME/uv.log"
UV
/bin/chmod +x "$HOME/.local/bin/uv"
"""


def test_installing_oo_installs_uv_first_where_there_is_none(tmp_path):
    (tmp_path / "installer.sh").write_text(PUTS_UV_IN)
    fetches = 'echo "$*" >> "$HOME/curl.log"; /bin/cat "$HOME/installer.sh"'
    tools = {"curl": fetches, "sh": 'exec /bin/sh "$@"', "ona": "true"}
    done = _install_where(tmp_path, tools)
    assert done.returncode == 0, done.stderr
    assert (tmp_path / "curl.log").read_text() == "-LsSf https://astral.sh/uv/install.sh\n"
    assert (tmp_path / "uv.log").read_text() == "tool install git+https://github.com/adamtrain/oo\n"
    assert cli.NO_ONA not in done.stdout


def test_installing_oo_leaves_the_uv_thats_there_alone(tmp_path):
    notes = 'echo "$*" >> "$HOME/uv.log"'
    done = _install_where(tmp_path, {"uv": notes, "curl": 'echo "$*" >> "$HOME/curl.log"'})
    assert done.returncode == 0, done.stderr
    assert not (tmp_path / "curl.log").exists()
    assert (tmp_path / "uv.log").read_text() == "tool install git+https://github.com/adamtrain/oo\n"
    assert cli.NO_ONA in done.stdout  # it's said, since there's no ona here


def test_installing_oo_fails_for_want_of_uv_with_nothing_to_fetch_it_with(tmp_path):
    done = _install_where(tmp_path, {})
    assert done.returncode != 0 and "uv" in done.stderr
    # pesterchum is installed the same way, so it's given uv the same way.
    rest = "cd && uv tool install git+https://github.com/adamtrain/pesterchum"
    assert cli.WITH_UV + rest == cli.INSTALL_PESTERCHUM


# `oo install`, for the environments there already are.

REINSTALL = ("--timeout", "600", "--", cli.REINSTALL_OO)


def test_install_puts_the_latest_oo_in_the_only_running_environment(calls):
    result = oo("install")
    assert result.exit_code == 0
    assert calls == [("environment", "exec", "11111111-aaaa", *REINSTALL)]
    assert "Installed oo in sam/feat-10 in 3s" in result.output
    # It says what a session that was already running has to be told.
    assert "~/.local/bin/oo guide" in " ".join(result.output.split())
    assert "OO_ONA_TOKEN" not in result.output


def test_install_all_is_every_running_environment_and_no_others(calls, envs):
    envs.append(Env.from_json(raw_env("44444444-dddd", "sam/billing", "running")))
    result = oo("install", "--all")
    assert result.exit_code == 0
    assert sorted(calls) == [
        ("environment", "exec", "11111111-aaaa", *REINSTALL),
        ("environment", "exec", "44444444-dddd", *REINSTALL),
    ]
    assert "Installed oo in sam/feat-10" in result.output
    assert "Installed oo in sam/billing" in result.output
    # With nothing running there's nothing to do, and with --all no branch to name.
    calls.clear()
    assert oo("install", "--all", "docs").exit_code == 1
    del envs[0], envs[-1]
    assert "Nothing is running." in oo("install", "--all").output
    assert calls == []


def test_install_starts_a_stopped_environment_you_name(calls):
    result = oo("install", "docs")
    assert result.exit_code == 0
    assert calls == [
        ("environment", "start", "33333333-cccc"),
        ("environment", "exec", "33333333-cccc", *REINSTALL),
    ]
    assert "Started sam/docs in 3s" in result.output


def test_install_says_what_an_environment_still_lacks_for_oo_to_be_you_there(
    calls, monkeypatch, envs
):
    envs.append(Env.from_json(raw_env("44444444-dddd", "sam/billing", "running")))
    fake = ona.quietly

    def quietly(*args, failed, on_tick=None):
        took, _ = fake(*args, failed=failed, on_tick=on_tick)
        lacks = f"{cli.NO_ONA}\n{cli.NO_TOKEN}\n" if "44444444-dddd" in args else ""
        return took, lacks

    monkeypatch.setattr(ona, "quietly", quietly)
    result = oo("install", "--all")
    said = " ".join(result.output.split())
    assert result.exit_code == 0 and "Installed oo in sam/billing" in said
    assert "ona isn't in sam/billing, and oo can't do anything there without it." in said
    assert "OO_ONA_TOKEN isn't set in sam/billing, so oo there can't see your other" in said
    assert "as an Ona secret called OO_ONA_TOKEN" in said
    assert "sam/feat-10, so" not in said  # the one that has it isn't named


def test_install_carries_on_past_an_environment_it_fails_in_then_says_so(calls, monkeypatch, envs):
    envs.append(Env.from_json(raw_env("44444444-dddd", "sam/billing", "running")))
    fake = ona.quietly

    def quietly(*args, failed, on_tick=None):
        if "11111111-aaaa" in args:
            raise OnaError(failed, detail="error: Git operation failed")
        return fake(*args, failed=failed, on_tick=on_tick)

    monkeypatch.setattr(ona, "quietly", quietly)
    result = oo("install", "--all")
    assert result.exit_code == 1
    assert "Couldn't install oo in sam/feat-10." in result.output
    assert "Git operation failed" in result.output
    assert "Installed oo in sam/billing" in result.output


def test_installing_oo_again_replaces_the_one_thats_there_and_says_whats_missing(tmp_path):
    notes = 'echo "$*" >> "$HOME/uv.log"'
    tools = {"uv": notes, "bash": "exit 1"}  # a login shell that has no ona and no token
    done = _install_where(tmp_path, tools, cli.REINSTALL_OO)
    assert done.returncode == 0, done.stderr
    again = "tool install --reinstall git+https://github.com/adamtrain/oo\n"
    assert (tmp_path / "uv.log").read_text() == again
    assert done.stdout.splitlines() == [cli.NO_ONA, cli.NO_TOKEN]
    # With ona there and the token in a variable, there's nothing to say. Only whether the
    # token is there is looked at, so it's never printed.
    tools = {"uv": notes, "ona": "true"}
    done = _install_where(tmp_path / "has", tools, cli.REINSTALL_OO, OO_ONA_TOKEN="a-token")
    assert done.returncode == 0 and done.stdout == "" and "a-token" not in done.stderr
    # An install that fails is a failure, whatever else is there.
    tools = {"uv": "echo no >&2; exit 2", "ona": "true"}
    done = _install_where(tmp_path / "wont", tools, cli.REINSTALL_OO, OO_ONA_TOKEN="a-token")
    assert done.returncode == 1 and "no" in done.stderr


@pytest.mark.skipif(not shutil.which("jq"), reason="needs jq")
def test_installing_oo_has_claude_code_start_past_its_first_run_screens_where_its_token_is(
    tmp_path,
):
    def real(name: str) -> str:
        return f'exec {shutil.which(name)} "$@"'

    tools = {"uv": "true", "ona": "true"} | {name: real(name) for name in ("mktemp", "cat", "rm")}
    surroundings = {"OO_ONA_TOKEN": "a-token", "CLAUDE_CODE_OAUTH_TOKEN": "not-a-real-one"}
    # It takes jq, and says so when it should have and couldn't.
    done = _install_where(tmp_path / "bare", tools, cli.REINSTALL_OO, **surroundings)
    assert done.returncode == 0 and done.stdout.splitlines() == [cli.NOT_PAST]
    home = tmp_path / "has"
    home.mkdir()
    (home / ".claude.json").write_text('{"userID": "u"}')
    tools["jq"] = real("jq")
    done = _install_where(home, tools, cli.REINSTALL_OO, **surroundings)
    assert done.returncode == 0 and done.stdout.splitlines() == [cli.PAST]
    noted = {"userID": "u", "hasCompletedOnboarding": True}
    assert json.loads((home / ".claude.json").read_text()) == noted
    assert "not-a-real-one" not in done.stdout + done.stderr
    # Once it's past them there's nothing to do, or to say.
    (home / "bin").rename(home / "was")
    done = _install_where(home, tools, cli.REINSTALL_OO, **surroundings)
    assert done.returncode == 0 and done.stdout == ""
    # Without the token the screens are how you get to sign in, so they're left to come up.
    done = _install_where(tmp_path / "no", tools, cli.REINSTALL_OO, OO_ONA_TOKEN="a-token")
    assert done.returncode == 0 and done.stdout == ""
    assert not (tmp_path / "no" / ".claude.json").exists()


def test_install_says_where_claude_code_now_starts_past_its_first_run_screens(
    calls, monkeypatch, envs
):
    envs.append(Env.from_json(raw_env("44444444-dddd", "sam/billing", "running")))
    fake = ona.quietly

    def quietly(*args, failed, on_tick=None):
        took, _ = fake(*args, failed=failed, on_tick=on_tick)
        return took, f"{cli.PAST}\n" if "44444444-dddd" in args else f"{cli.NOT_PAST}\n"

    monkeypatch.setattr(ona, "quietly", quietly)
    said = " ".join(oo("install", "--all").output.split())
    assert "✓ Claude Code in sam/billing now starts past its first-run screens" in said
    assert "! Couldn't have Claude Code in sam/feat-10 start past its first-run screens." in said


def test_new_installs_oo_every_time_once_the_variable_is_set(calls, monkeypatch):
    monkeypatch.setenv("OO_OO", "1")
    oo("new")
    assert calls == [CREATE, PULL, INSTALL_OO, CONNECT]


def library(tmp_path, name: str, text: str) -> None:
    path = tmp_path / "oo" / f"{name}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_the_list_as_json_has_each_environment_with_its_pull_request_and_group(box, monkeypatch):
    pr = PullRequest(number=42, state="approved", url="https://github.com/acme/widgets/pull/42")
    asked = {}

    def lookup(envs, **how):
        asked.update(how)
        return {"11111111-aaaa": BranchStatus(pr=pr, pushed=True)}

    monkeypatch.setattr(github, "lookup", lookup)
    assert oo("group", "feat-10", "Billing").exit_code == 0
    result = oo("ls", "--json")
    assert result.exit_code == 0
    listed = json.loads(result.stdout)
    assert [e["branch"] for e in listed] == ["sam/feat-10", "sam/feat-10-2", "sam/docs"]
    first, second, _ = listed
    assert (first["group"], first["pushed"], first["pull_request"]["number"]) == (
        "Billing",
        True,
        42,
    )
    assert (second["group"], second["pushed"], second["uncommitted"]) == (None, None, 1)
    # Asked as oo ui asks, for how each pull request's checks and reviews stand.
    assert asked["more"] is True and asked["blocking"] == store.BLOCKING


def test_the_list_as_json_asks_zippy_where_a_queued_pull_request_is(box, monkeypatch):
    url = "https://github.com/acme/widgets/pull/42"
    site = "https://zippy.example.com"
    queued = PullRequest(42, "approved", url, box="IC_1", ticked=True, stage="queued", site=site)
    found = {"11111111-aaaa": BranchStatus(pr=queued, pushed=True)}
    monkeypatch.setattr(github, "lookup", lambda envs, **how: found)
    asked = []

    def ask(env_id, repo, where):
        asked.append((env_id, repo, where))
        return zippy.Line({7: 1, 9: 2, 42: 3})

    monkeypatch.setattr(zippy, "ask", ask)
    result = oo("ls", "--json")
    assert result.exit_code == 0
    assert json.loads(result.stdout)[0]["pull_request"]["queued"] == 3
    assert asked == [("11111111-aaaa", ("acme", "widgets"), site)]
    # Where the settings say Zippy is, that's where, whatever the queue's comment says.
    store.Settings(zippy="https://yours.example.com").save()
    assert oo("ls", "--json").exit_code == 0
    assert asked[-1][2] == "https://yours.example.com"
    # With no answer, what it said last stands for a while, and then it's what GitHub said.
    monkeypatch.setattr(zippy, "ask", lambda env_id, repo, where: None)
    assert json.loads(oo("ls", "--json").stdout)[0]["pull_request"]["queued"] == 3
    zippy.SEEN.clear()
    assert json.loads(oo("ls", "--json").stdout)[0]["pull_request"]["queued"] is None


def test_the_list_as_json_is_empty_with_no_environments(box, envs):
    envs.clear()
    result = oo("ls", "--json")
    assert result.exit_code == 0
    assert json.loads(result.stdout) == []


def test_sessions_lists_what_every_running_environment_has_going(box):
    result = oo("sessions")
    assert result.exit_code == 0
    assert "feat-10" in result.stdout
    assert "oo-1   working           Claude 1" in result.stdout
    assert "oo-2   at its prompt     Self-review" in result.stdout


def test_sessions_says_what_one_that_hasnt_begun_is_stopped_at(box):
    # Claude Code in a new environment asks to be signed in to before anything else.
    box.sessions["11111111-aaaa"] += [Kept("oo-3", "New work"), Kept("oo-4", "Old one")]
    box.screens = {"oo-3": " Select login method:\n > 1. Claude account with subscription"}
    result = oo("sessions")
    assert "oo-3   needs signing in  New work" in result.stdout
    assert "oo-4   no state          Old one" in result.stdout
    listed = json.loads(oo("sessions", "--json").stdout)
    assert [(s["session"], s["state"], s["needs"]) for s in listed] == [
        ("oo-1", "working", None),
        ("oo-2", "idle", None),
        ("oo-3", None, "sign-in"),
        ("oo-4", None, None),
    ]


def test_sessions_as_json_says_what_each_is_doing(box):
    result = oo("sessions", "--json")
    assert [(s["session"], s["state"], s["branch"]) for s in json.loads(result.stdout)] == [
        ("oo-1", "working", "sam/feat-10"),
        ("oo-2", "idle", "sam/feat-10"),
    ]


def test_sessions_in_a_stopped_environment_are_none(box):
    result = oo("sessions", "docs", "--json")
    assert result.exit_code == 0
    assert json.loads(result.stdout) == []


def test_run_starts_a_session_on_what_its_asked_and_prints_its_name(box):
    result = oo("run", "feat-10", "Fix the build.", "--another")
    assert result.exit_code == 0
    assert result.stdout == "oo-3\n"
    assert "Started Claude 3 in sam/feat-10" in result.output
    where = ("11111111-aaaa", "/workspaces/widgets")
    assert box.started == [(*where, "oo-3", "Claude 3", "Fix the build.", ())]


def test_run_gives_an_environment_that_has_a_session_no_second_one_unasked(box):
    # One session to an environment, so that a person can follow what's done there.
    result = oo("run", "feat-10", "Fix the build.")
    assert result.exit_code == 1
    said = " ".join(result.output.split())
    assert "sam/feat-10 already has a session: oo-1 (Claude 1), working, and 1 more." in said
    assert 'oo send feat-10 -s oo-1 "…"' in said
    assert "--another" in said
    assert box.started == []
    assert result.stdout == ""


def test_run_starts_a_stopped_environment_first(box, calls):
    result = oo("run", "docs", "-", "--label", "Docs pass", "--json", input="Tidy the docs.\n")
    assert result.exit_code == 0
    assert calls == [("environment", "start", "33333333-cccc")]
    assert box.started[0][2:5] == ("oo-1", "Docs pass", "Tidy the docs.")
    assert json.loads(result.stdout)["session"] == "oo-1"


def test_run_takes_a_name_no_session_waiting_to_come_back_has(box):
    left = store.Left("", [Kept("oo-7", "Claude 7", session="abc-7")])
    store.save_left({"11111111-aaaa": left})
    assert oo("run", "feat-10", "--another").stdout == "oo-8\n"
    assert box.started[0][2:5] == ("oo-8", "Claude 8", "")


def test_run_asks_a_prompt_from_the_library_with_its_blanks_filled_in(box, tmp_path):
    store.Settings(claude_args="--permission-mode acceptEdits").save()
    library(
        tmp_path,
        "work/ticket",
        "---\ntitle: Work a ticket\nmodel: sonnet\n---\n"
        "On {{branch}} in {{repo}}: {{task}}\n\nStyle: {{style=plain}}.",
    )
    result = oo(
        "run",
        "feat-10",
        "--another",
        "-p",
        "work/ticket",
        "-s",
        "task=-",
        input="Add the\nexport.\n",
    )
    assert result.exit_code == 0
    [(_, _, name, label, asked, args)] = box.started
    assert (name, label) == ("oo-3", "Work a ticket")
    assert asked == "On sam/feat-10 in widgets: Add the\nexport.\n\nStyle: plain."
    # Your settings' arguments, and then the prompt's own model and effort.
    assert args == ("--permission-mode", "acceptEdits", "--model", "sonnet", "--effort", "high")


def test_run_goes_by_a_prompts_title_too(box, tmp_path):
    library(tmp_path, "work/ticket", "---\ntitle: Work a ticket\n---\nDo {{task}}.")
    assert oo("run", "feat-10", "--another", "-p", "work a ticket", "-s", "task=it").exit_code == 0
    assert box.started[0][4] == "Do it."


@pytest.mark.parametrize(
    ("args", "says"),
    [
        (["-p", "work/ticket"], "blanks with nothing to fill them in: task"),
        (["-p", "work/ticket", "-s", "task=it", "-s", "tsak=x"], "no blank called tsak"),
        (["-p", "work/tickets", "-s", "task=it"], 'nothing called "work/tickets"'),
        (["-p", "work/ticket", "-s", "task"], "--set takes name=value"),
        (["-p", "work/ticket", "Do it."], "--prompt or something to ask, not both"),
        (["-s", "task=it", "Do it."], "needs --prompt"),
    ],
)
def test_run_starts_nothing_it_cant_ask_properly(box, tmp_path, args, says):
    library(tmp_path, "work/ticket", "Do {{task}} on {{branch}}.")
    result = oo("run", "feat-10", *args)
    assert result.exit_code == 1
    assert says in " ".join(result.output.split())
    assert box.started == []


def test_run_says_what_a_session_that_hasnt_begun_is_stopped_at(box):
    box.begins = False
    box.screens = {"oo-1": " Let's get started.\n Choose the text style that looks best"}
    result = oo("run", "docs", "Tidy the docs.", "--json")
    assert result.exit_code == 0
    said = " ".join(result.output.split())
    assert "Claude 1 hasn't begun on it. Claude Code there is at its first-run screens" in said
    assert "That's for a person to answer, in the session itself" in said
    started = json.loads(result.stdout)
    assert (started["session"], started["state"], started["needs"]) == ("oo-1", None, "setup")


def test_run_says_so_of_one_stopped_at_a_screen_it_doesnt_know_too(box):
    box.begins = False
    result = oo("run", "docs", "Tidy the docs.")
    assert result.exit_code == 0 and result.stdout == "oo-1\n"
    assert "It's at a screen of Claude Code's own." in " ".join(result.output.split())


def test_run_says_so_when_claude_code_ends_as_soon_as_it_starts(box):
    box.starts = False
    result = oo("run", "feat-10", "Fix the build.", "--another")
    assert result.exit_code == 1
    assert "Claude Code ended as soon as it started" in result.output
    assert result.stdout == ""


def test_tell_types_at_a_sessions_prompt(box):
    result = oo("tell", "feat-10", "self-review", "-", "--wait", "90", input="Carry on.\n")
    assert result.exit_code == 0
    assert "Told Self-review in sam/feat-10" in result.output
    assert box.told == [("11111111-aaaa", "oo-2", "Carry on.", 90, False)]


@pytest.mark.parametrize(
    ("comes", "says"),
    [
        ("working", "is in the middle of a turn, so nothing was sent"),
        ("waiting", "is waiting on you, so nothing was sent"),
        ("unknown", "has no hooks to say what it's doing, so nothing was sent"),
        ("gone", "ended before it could be told"),
    ],
)
def test_tell_fails_when_the_session_wasnt_told(box, comes, says):
    box.comes = comes
    result = oo("tell", "feat-10", "1", "Carry on.")
    assert result.exit_code == 1
    assert says in " ".join(result.output.split())


def test_tell_names_the_sessions_there_are_when_it_cant_find_one(box):
    result = oo("tell", "feat-10", "review", "Carry on.")
    assert result.exit_code == 1
    assert 'No session in sam/feat-10 is called "review"' in result.output
    assert "oo-1 (Claude 1), oo-2 (Self-review)" in result.output
    assert box.told == []


def test_tell_has_nothing_to_tell_in_a_stopped_environment(box):
    result = oo("tell", "docs", "1", "Carry on.")
    assert result.exit_code == 1
    assert "sam/docs is stopped, so nothing is running in it" in result.output


def test_said_prints_what_claude_last_said(box):
    result = oo("said", "feat-10", "oo-2")
    assert result.exit_code == 0
    assert result.stdout == "What abc-2 said.\n"


def test_said_as_json_comes_with_what_the_session_is_doing(box):
    said = json.loads(oo("said", "feat-10", "2", "--json").stdout)
    assert (said["session"], said["state"], said["said"]) == ("oo-2", "idle", "What abc-2 said.")


def test_said_needs_to_know_which_conversation_a_session_is_in(box):
    box.sessions["11111111-aaaa"].append(Kept("oo-3", "Old one"))
    result = oo("said", "feat-10", "3")
    assert result.exit_code == 1
    assert "doesn't know which conversation Old one" in result.output


def box_calls(box) -> list[tuple[str, ...]]:
    return [call for call in box.calls if call[:2] == ("environment", "create")]


def test_new_puts_it_in_a_group_and_prints_its_id(box):
    result = oo("new", "-t", "none", "--group", "Billing")
    assert result.exit_code == 0
    assert result.stdout == "99999999-new\n"
    assert "Put it in Billing" in result.output
    # Its group is the front of the name Ona is given for it.
    assert box_calls(box) == [(*CREATE, "--name", "Billing /")]


def test_new_keeps_its_own_name_behind_its_group(box):
    assert oo("new", "-t", "none", "--group", "Billing", "--name", "Exports API").exit_code == 0
    assert box_calls(box) == [(*CREATE, "--name", "Billing / Exports API")]


@pytest.mark.parametrize(
    ("args", "says"),
    [
        (["--name", "a / b"], 'A name can\'t have "/" in it with a space either side.'),
        (["--group", "G" * 30, "--name", "n" * 60], "up to 80 characters, the group included"),
    ],
)
def test_new_wont_ask_ona_for_a_name_it_cant_keep(calls, args, says):
    result = oo("new", "-t", "none", *args)
    assert result.exit_code == 1 and says in " ".join(result.output.split())
    assert calls == []


def changes(calls) -> list[tuple[str, str]]:
    """The environments Ona was asked to rename, and what to."""
    return sorted((c[2], c[4]) for c in calls if c[:2] == ("environment", "update"))


def test_name_renames_an_environment_and_keeps_its_group(box, calls):
    assert oo("group", "docs", "Billing").exit_code == 0
    result = oo("name", "docs", " Exports   API ", "--json")
    assert result.exit_code == 0, result.output
    assert "sam/docs is called Exports API" in result.output
    assert changes(calls) == [
        ("33333333-cccc", "Billing /"),
        ("33333333-cccc", "Billing / Exports API"),
    ]
    assert json.loads(result.stdout) == {
        "environment": "docs",
        "branch": "sam/docs",
        "name": "Exports API",
        "group": "Billing",
        "phase": "stopped",
    }
    # With no name at all, it keeps only its group.
    assert oo("name", "docs", "--none").exit_code == 0
    assert changes(calls)[0] == ("33333333-cccc", "Billing /")
    assert "sam/docs has no name" in oo("name", "docs", "--none").output


def test_name_and_group_are_for_the_environment_theyre_run_in_given_no_other(
    box, calls, monkeypatch
):
    outside = oo("name", "Exports API")
    assert outside.exit_code == 1 and "say which one" in outside.output
    assert oo("group").exit_code == 1 and calls == []
    monkeypatch.setenv("ONA_ID", "11111111-aaaa")
    assert oo("name", "Exports API").exit_code == 0
    assert oo("group", "Billing").exit_code == 0
    assert changes(calls) == [
        ("11111111-aaaa", "Billing / Exports API"),
        ("11111111-aaaa", "Exports API"),
    ]
    assert oo("name").stdout == "Exports API\n" and oo("group").stdout == "Billing\n"
    me = json.loads(oo("me", "--json").stdout)
    assert (me["name"], me["group"]) == ("Exports API", "Billing")
    # Nobody else did it, so the sessions there aren't told what they just did.
    assert box.posted == []


def test_group_puts_environments_in_a_group_and_takes_them_out(box, calls):
    result = oo("group", "feat-10", "docs", " Bil/ling ", "--json")
    assert result.exit_code == 0, result.output
    assert "sam/feat-10 and sam/docs are in Bil-ling" in result.output
    assert changes(calls) == [("11111111-aaaa", "Bil-ling /"), ("33333333-cccc", "Bil-ling /")]
    assert [(e["environment"], e["group"]) for e in json.loads(result.stdout)] == [
        ("feat-10", "Bil-ling"),
        ("docs", "Bil-ling"),
    ]
    # A group that's there already is the one meant, however it's typed, and what's in it
    # already isn't renamed again.
    del calls[:]
    assert oo("group", "feat-10", "feat-10-2", "bil-LING").exit_code == 0
    assert changes(calls) == [("22222222-bbbb", "Bil-ling /")]
    del calls[:]
    result = oo("group", "docs", "--none")
    assert "sam/docs is in no group" in result.output
    assert changes(calls) == [("33333333-cccc", "")]


def test_a_group_can_be_renamed_for_everything_in_it(box, calls):
    assert oo("group", "feat-10", "docs", "Billing").exit_code == 0
    assert oo("name", "docs", "Exports API").exit_code == 0
    del calls[:]
    result = oo("group", "--rename", "billing", "Invoices")
    assert result.exit_code == 0, result.output
    assert "Billing is called Invoices" in result.output
    assert changes(calls) == [
        ("11111111-aaaa", "Invoices /"),
        ("33333333-cccc", "Invoices / Exports API"),
    ]
    missing = oo("group", "--rename", "Nothing", "Invoices")
    assert missing.exit_code == 1 and 'No environment is in a group called "Nothing"' in (
        " ".join(missing.output.split())
    )


def test_the_sessions_in_an_environment_somebody_else_renames_are_told(box, monkeypatch):
    monkeypatch.setenv("ONA_ID", "33333333-cccc")
    monkeypatch.setattr(agents, "session_here", lambda: ("oo-1", "Plan the epic"))
    assert oo("group", "feat-10", "feat-10-2", "Billing").exit_code == 0
    # Only the one that's running has anybody in it to tell.
    [(env_id, said, only, skip)] = box.posted
    assert (env_id, only, skip) == ("11111111-aaaa", "", "")
    assert said.startswith("[oo message] From: docs, session oo-1 (Plan the epic). To: every")
    assert 'Your environment is now in the group "Billing". Others reach you as: feat-10.' in said
    assert oo("name", "feat-10", "Exports API").exit_code == 0
    assert 'Your environment is now called "Exports API".' in box.posted[-1][1]


def test_a_name_ona_wont_keep_fails_and_says_why(box, calls):
    result = oo("name", "docs", "it wont do")
    assert result.exit_code == 1
    assert "sam/docs: Ona couldn't rename the environment." in result.output
    assert "Ona says no." in result.output and "is called" not in result.output


def test_groups_lists_each_group_and_whats_in_it(box, calls):
    assert "No groups yet." in oo("groups").output
    assert oo("group", "feat-10", "docs", "Billing").exit_code == 0
    assert oo("name", "docs", "Exports API").exit_code == 0
    result = oo("groups")
    assert result.stdout.splitlines() == [
        "Billing  (2 environments)",
        "  feat-10                  running",
        "  docs                     stopped   Exports API",
        "No group  (1 environment)",
        "  feat-10-2                stopped",
    ]
    listed = json.loads(oo("groups", "--json").stdout)
    assert [(g["group"], [e["environment"] for e in g["environments"]]) for g in listed] == [
        ("Billing", ["feat-10", "docs"]),
        (None, ["feat-10-2"]),
    ]


def test_send_to_a_group_is_for_every_environment_in_it(box):
    assert oo("group", "feat-10", "docs", "Billing").exit_code == 0
    result = oo("send", "--group", "billing", "Rebase, please.")
    assert result.exit_code == 0, result.output
    env_id, said, _, _ = box.posted[-1]  # the one in it that's running
    assert env_id == "11111111-aaaa" and "To: every agent in the group Billing." in said
    assert len(box.posted) == 2  # that, and its being told it was put in the group
    missing = oo("send", "--group", "Nothing", "Hello.")
    assert missing.exit_code == 1 and "No environment is in a group called" in missing.output


def test_the_groups_an_earlier_oo_kept_here_go_into_names_on_ona_the_first_time(
    box, calls, tmp_path
):
    folder = tmp_path / "oo"
    folder.mkdir(exist_ok=True)
    kept = [{"name": "Billing", "environments": ["11111111-aaaa", "long-gone"]}]
    (folder / "groups.json").write_text(json.dumps({"groups": kept}))
    result = oo("groups", "--json")
    assert "Moved the group of 1 environment into its name on Ona" in result.output
    assert changes(calls) == [("11111111-aaaa", "Billing /")]
    assert json.loads(result.stdout)[0]["group"] == "Billing"
    assert not (folder / "groups.json").exists()
    # And never again.
    assert "Moved" not in oo("groups").output and len(changes(calls)) == 1
