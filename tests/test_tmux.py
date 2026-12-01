from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import time
import uuid
from datetime import UTC, datetime

import pytest

from oo import ssh, tmux
from oo.tmux import Kept


def script_of(command: str) -> str:
    outer = shlex.split(command)
    assert outer[:2] == ["bash", "-lc"]
    return outer[2]


def test_attach_starts_claude_in_the_repo_on_ours_own_tmux_server(monkeypatch):
    monkeypatch.delenv("OO_CLAUDE_ARGS", raising=False)
    script = script_of(tmux.attach("/workspaces/my repo", "oo-2", "Self review"))
    assert script.startswith("cd '/workspaces/my repo' 2>/dev/null; ")
    assert "command -v claude" in script and "command -v tmux" in script
    start = script[script.index("exec tmux") :]
    assert start.startswith("exec tmux -L oo -f /dev/null start-server \\; set -g status off \\; ")
    # -A shows one that's already running rather than starting another.
    assert "new-session -A -s oo-2 -c '/workspaces/my repo' 'claude --settings " in start
    assert start.endswith("set -t oo-2 @oo_label 'Self review'")


def claude_in(script: str) -> list[str]:
    """What a new session runs, with the hooks oo gives it taken out, once they've been seen."""
    session = shlex.split(script[script.index("new-session") :])
    claude = shlex.split(next(word for word in session if word.startswith("claude ")))
    assert claude[:2] == ["claude", "--settings"] and json.loads(claude[2])["hooks"]
    return [claude[0], *claude[3:]]


def test_a_sessions_hooks_tell_tmux_what_its_doing():
    settings = json.loads(tmux.hooks("oo-2"))
    said = {
        (event, group.get("matcher", "")): hook["command"]
        for event, groups in settings["hooks"].items()
        for group in groups
        for hook in group["hooks"]
    }
    told = "tmux -L oo -f /dev/null set -t =oo-2: @oo_state {} >/dev/null 2>&1"
    assert said == {
        ("SessionStart", "startup|resume|clear"): told.format("idle"),
        ("UserPromptSubmit", ""): told.format("working"),
        # Leave to use a tool, and Claude's questions, are both asked for this way.
        ("PermissionRequest", ""): told.format("waiting"),
        ("Notification", "permission_prompt|elicitation_dialog"): told.format("waiting"),
        ("PostToolUse", ""): told.format("working"),
        ("PostToolUseFailure", ""): told.format("working"),
        ("Stop", ""): told.format("idle"),
        ("StopFailure", ""): told.format("idle"),
    }
    # One that hangs can't hold Claude Code up for long.
    hooks = [h for groups in settings["hooks"].values() for g in groups for h in g["hooks"]]
    assert all(hook["type"] == "command" and hook["timeout"] == 5 for hook in hooks)


def test_attach_hands_claude_a_prompt_and_your_arguments(monkeypatch):
    monkeypatch.setenv("OO_CLAUDE_ARGS", "--model opus")
    script = script_of(tmux.attach("", "oo-1", "Fix", "Fix Sam's build; rm -rf nothing"))
    # tmux gives its one argument to a shell, which must see the prompt as one word.
    assert claude_in(script) == ["claude", "--model", "opus", "Fix Sam's build; rm -rf nothing"]


def test_attach_adds_arguments_of_the_sessions_own_after_yours(monkeypatch):
    monkeypatch.setenv("OO_CLAUDE_ARGS", "--model opus")
    script = script_of(tmux.attach("", "oo-1", "Fix", "Fix it", ("--model", "my model")))
    assert claude_in(script) == ["claude", "--model", "opus", "--model", "my model", "Fix it"]
    assert tmux.command("env-1", "", "oo-1", "Fix", "Fix it", ["--verbose"])[-1] == tmux.attach(
        "", "oo-1", "Fix", "Fix it", ["--verbose"]
    )


def test_without_tmux_claude_still_runs_and_says_it_wont_last(monkeypatch):
    monkeypatch.delenv("OO_CLAUDE_ARGS", raising=False)
    script = script_of(tmux.attach("/w", "oo-1", "x"))
    # It goes without its hooks, which would have nowhere to keep its state.
    assert f"|| {{ echo {shlex.quote(tmux.NO_TMUX)}; exec claude; }}; " in script


def test_command_is_ssh_with_a_terminal(monkeypatch):
    monkeypatch.setattr(ssh, "binary", lambda name: f"/bin/{name}")
    command = tmux.command("env-1", "/w", "oo-1", "Claude 1")
    assert command == [
        "/bin/ssh",
        "-t",
        "env-1.ona.environment",
        tmux.attach("/w", "oo-1", "Claude 1"),
    ]


def test_labels_are_kept_to_what_a_listing_can_carry():
    assert tmux.clean("  Review | merge\n it ") == "Review / merge it"


def test_parse_lists_oos_sessions_in_the_order_they_started():
    found = tmux.parse(
        "oo-10|1796073900|waiting|Self-review\noo-2|1796073807||\nscratch|1|working|not ours\n\n"
    )
    assert found == [
        Kept("oo-2", "oo-2", datetime.fromtimestamp(1796073807, UTC)),
        Kept("oo-10", "Self-review", datetime.fromtimestamp(1796073900, UTC), "waiting"),
    ]
    assert tmux.parse("") == []
    # A state oo doesn't know is no state: it only goes by what its own hooks say.
    assert [kept.state for kept in tmux.parse("oo-1|1|busy|x\noo-2|1|idle|y\n")] == ["", "idle"]


def test_next_name_is_one_past_the_highest():
    assert tmux.next_name([]) == "oo-1"
    assert tmux.next_name(["oo-1", "oo-7", "oo-x"]) == "oo-8"


def test_ending_a_session_asks_over_ssh(monkeypatch):
    asked = []
    monkeypatch.setattr(
        ssh, "capture", lambda env_id, command, **_: asked.append((env_id, script_of(command)))
    )
    tmux.end("env-1", "oo-1")
    assert asked == [("env-1", "tmux -L oo -f /dev/null kill-session -t =oo-1 2>/dev/null; true")]


def test_a_watchs_listings_arrive_whole_and_its_beats_say_nothing():
    sent = ["oo-1|1|working|Fix\n", ".\n", ":\n", "\n", ".\n", "oo-1|1|idle|Fix\n", "oo-2|1"]
    heard = [[(kept.name, kept.state) for kept in found] for found in tmux.frames(sent)]
    # The last hasn't all arrived, so it isn't a listing yet.
    assert heard == [[("oo-1", "working")], []]


def test_a_watch_is_one_ssh_connection_that_hears_when_its_gone_quiet(monkeypatch):
    started = []

    class Process:
        stdout = iter(["oo-1|1|waiting|Fix\n", ".\n"])
        ended = False

        def __init__(self, command, **kwargs):
            started.append(command)

        def poll(self):
            return 0 if self.ended else None

        def kill(self):
            Process.ended = True

        def wait(self):
            return 0

    monkeypatch.setattr(ssh, "binary", lambda name: f"/bin/{name}")
    monkeypatch.setattr(subprocess, "Popen", Process)
    watch = tmux.Watch("env-1")
    assert [[kept.state for kept in found] for found in watch.listings()] == [["waiting"]]
    [command] = started
    assert command[:3] == ["/bin/ssh", "-o", "BatchMode=yes"]
    assert "ServerAliveInterval=15" in command and command[-2] == "env-1.ona.environment"
    assert command[-1] == tmux.watching_script() and Process.ended
    # One that's been stopped before it starts never connects.
    watch.stop()
    assert list(watch.listings()) == [] and len(started) == 1


@pytest.mark.skipif(not shutil.which("tmux"), reason="needs tmux")
def test_the_real_tmux_keeps_lists_and_ends_sessions(monkeypatch, tmp_path):
    """The shell oo sends, run here against a tmux server of its own, with a stand-in claude."""
    server = f"oo-test-{uuid.uuid4().hex[:8]}"
    monkeypatch.setattr(tmux, "SERVER", server)
    monkeypatch.delenv("OO_CLAUDE_ARGS", raising=False)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "claude").write_text('#!/bin/sh\necho "claude got: $*"\nsleep 60\n')
    (bin_dir / "claude").chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "HOME": str(tmp_path)}

    def run(command: str, **kwargs) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            command, shell=True, capture_output=True, text=True, env=env, **kwargs
        )

    try:
        # With no terminal to show it on, tmux starts the session and then can't attach.
        started = tmux.attach(str(tmp_path), "oo-1", "Fix | the build", "Fix it")
        run(started.replace("new-session -A", "new-session -d"), timeout=20)
        [kept] = tmux.parse(run(tmux.listing_script(), timeout=20).stdout)
        assert (kept.name, kept.label) == ("oo-1", "Fix / the build")
        assert kept.created is not None
        shown = ""
        for _ in range(50):  # the stand-in takes a moment to say its piece
            shown = run(f"tmux -L {server} capture-pane -p -t oo-1", timeout=20).stdout
            if "claude got" in shown:
                break
            time.sleep(0.1)
        assert "claude got: --settings " in shown and shown.rstrip().endswith("Fix it")
        # It has no state until a hook gives it one, which the hooks do just as they're written.
        assert kept.state == ""
        hook = json.loads(tmux.hooks("oo-1"))["hooks"]["PermissionRequest"][0]["hooks"][0]
        assert run(hook["command"], timeout=20).returncode == 0
        [kept] = tmux.parse(run(tmux.listing_script(), timeout=20).stdout)
        assert (kept.state, kept.label) == ("waiting", "Fix / the build")
        # A watch says so too, and again when the session ends.
        monkeypatch.setattr(tmux, "BEAT_AFTER", 1)
        watching = subprocess.Popen(
            tmux.watching_script(), shell=True, stdout=subprocess.PIPE, text=True, env=env
        )
        assert watching.stdout
        heard = tmux.frames(watching.stdout)
        assert [(k.name, k.state) for k in next(heard)] == [("oo-1", "waiting")]
        # Ending it takes it off the list.
        run(f"tmux -L {server} kill-session -t =oo-1", timeout=20)
        assert next(heard) == []
        assert tmux.parse(run(tmux.listing_script(), timeout=20).stdout) == []
        # With nobody reading any more, the watch stops at its next beat.
        watching.stdout.close()
        assert watching.wait(timeout=20) is not None
    finally:
        run(f"tmux -L {server} kill-server", timeout=20)
