from __future__ import annotations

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
    assert "new-session -A -s oo-2 -c '/workspaces/my repo' claude \\; " in start
    assert start.endswith("set -t oo-2 @oo_label 'Self review'")


def test_attach_hands_claude_a_prompt_and_your_arguments(monkeypatch):
    monkeypatch.setenv("OO_CLAUDE_ARGS", "--model opus")
    script = script_of(tmux.attach("", "oo-1", "Fix", "Fix Sam's build; rm -rf nothing"))
    # tmux gives its one argument to a shell, which must see the prompt as one word.
    session = shlex.split(script[script.index("new-session") :])
    assert shlex.split(session[4]) == [
        "claude",
        "--model",
        "opus",
        "Fix Sam's build; rm -rf nothing",
    ]


def test_without_tmux_claude_still_runs_and_says_it_wont_last(monkeypatch):
    monkeypatch.delenv("OO_CLAUDE_ARGS", raising=False)
    script = script_of(tmux.attach("/w", "oo-1", "x"))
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
        "oo-10|1796073900|1796073960|Self-review\n"
        "oo-2|1796073807|1796073807|\n"
        "scratch|1|1|not ours\n"
        "\n"
    )
    assert found == [
        Kept(
            "oo-2",
            "oo-2",
            datetime.fromtimestamp(1796073807, UTC),
            datetime.fromtimestamp(1796073807, UTC),
        ),
        Kept(
            "oo-10",
            "Self-review",
            datetime.fromtimestamp(1796073900, UTC),
            datetime.fromtimestamp(1796073960, UTC),
        ),
    ]
    assert tmux.parse("") == []


def test_next_name_is_one_past_the_highest():
    assert tmux.next_name([]) == "oo-1"
    assert tmux.next_name(["oo-1", "oo-7", "oo-x"]) == "oo-8"


def test_listing_and_ending_ask_over_ssh(monkeypatch):
    asked = []

    def capture(env_id, command, *, failed, timeout):
        asked.append((env_id, script_of(command)))
        return "oo-1|1796073807|1796073807|Claude 1\n"

    monkeypatch.setattr(ssh, "capture", capture)
    assert [kept.label for kept in tmux.listing("env-1")] == ["Claude 1"]
    tmux.end("env-1", "oo-1")
    assert asked[0][1].startswith(
        "command -v tmux >/dev/null || exit 0; tmux -L oo -f /dev/null list-"
    )
    assert asked[1] == ("env-1", "tmux -L oo -f /dev/null kill-session -t =oo-1 2>/dev/null; true")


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
        assert "claude got: Fix it" in shown
        # Ending it takes it off the list.
        run(f"tmux -L {server} kill-session -t =oo-1", timeout=20)
        assert tmux.parse(run(tmux.listing_script(), timeout=20).stdout) == []
    finally:
        run(f"tmux -L {server} kill-server", timeout=20)
