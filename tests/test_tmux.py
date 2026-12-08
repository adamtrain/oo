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
    words = shlex.split(start)
    at = words.index("new-session")
    assert words[at : at + 6] == ["new-session", "-A", "-s", "oo-2", "-c", "/workspaces/my repo"]
    # A new one has tmux note what its Claude Code was started with, and then becomes it.
    noted = "tmux -L oo -f /dev/null set -t '=oo-2:' @oo_args '[]' >/dev/null 2>&1"
    assert words[at + 6].startswith(f"{noted}; exec claude --settings ")
    assert start.endswith("set -t oo-2 @oo_label 'Self review'")


def claude_in(script: str) -> list[str]:
    """What a new session runs, with the hooks oo gives it taken out, once they've been seen."""
    session = shlex.split(script[script.index("new-session") :])
    runs = next(word for word in session if "; exec claude " in word)
    claude = shlex.split(runs.partition("; exec ")[2])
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
    told = "tmux -L oo -f /dev/null set -t '=oo-2:' @oo_state {} >/dev/null 2>&1"
    # Whenever a conversation starts in it, whatever started it, tmux hears which it is.
    which = said.pop(("SessionStart", ""))
    assert which.startswith('id=$(sed -n \'s/.*"session_id"') and which.endswith(
        '[ -n "$id" ] && tmux -L oo -f /dev/null set -t \'=oo-2:\' @oo_session "$id" '
        ">/dev/null 2>&1"
    )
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
        'oo-10|1796073900|waiting|c0ffee-12|["--model","opus"]|Self-review\n'
        "oo-2|1796073807||||\nscratch|1|working|||not ours\n\n"
    )
    assert found == [
        Kept("oo-2", "oo-2", datetime.fromtimestamp(1796073807, UTC)),
        Kept(
            "oo-10",
            "Self-review",
            datetime.fromtimestamp(1796073900, UTC),
            "waiting",
            "c0ffee-12",
            ("--model", "opus"),
        ),
    ]
    assert tmux.parse("") == []
    # A state oo doesn't know is no state: it only goes by what its own hooks say.
    assert [k.state for k in tmux.parse("oo-1|1|busy|||x\noo-2|1|idle|||y\n")] == ["", "idle"]
    # Ending one that's at work or waiting on you would cut a turn short. Not one at its prompt.
    states = ("working", "waiting", "idle", "")
    assert [Kept("oo-1", "x", state=state).cut for state in states] == [True, True, False, False]


def test_arguments_are_kept_as_a_listing_can_carry_them():
    args = ("--model", "a|b c", "--append-system-prompt", "one\ntwo 'three' \"four\"")
    kept = tmux.pack(args)
    assert "|" not in kept and "\n" not in kept
    assert tmux.unpack(kept) == args
    assert tmux.unpack(tmux.pack([])) == ()
    # What isn't a list of them is none: an earlier oo's sessions kept nothing.
    assert tmux.unpack("") == tmux.unpack("{}") == tmux.unpack('["a", 1]') == ()
    [found] = tmux.parse(f"oo-1|1|idle|abc|{kept}|Fix\n")
    assert (found.args, found.label, found.session) == (args, "Fix", "abc")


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


def listing() -> str:
    """The shell that lists oo's sessions, a line each, as the last thing a script does."""
    fields = "#{session_name}|#{session_created}|#{@oo_state}|#{@oo_session}|#{@oo_args}"
    return f"tmux -L oo -f /dev/null list-sessions -F '{fields}|#{{@oo_label}}' 2>/dev/null"


def test_ending_every_session_asks_once_and_says_what_each_was(monkeypatch):
    asked = []

    def capture(env_id, command, **_):
        asked.append((env_id, script_of(command)))
        return 'oo-1|1|working|abc-1|["--model","opus"]|Fix\noo-2|1|idle|||Old\n'

    monkeypatch.setattr(ssh, "capture", capture)
    found = tmux.end_all("env-1")
    assert [(k.name, k.state, k.session, k.args, k.cut) for k in found] == [
        ("oo-1", "working", "abc-1", ("--model", "opus"), True),
        ("oo-2", "idle", "", (), False),
    ]
    [(env_id, script)] = asked
    assert env_id == "env-1" and script.startswith("command -v tmux >/dev/null || exit 0; ")
    # They're listed as they are just before, and then it's the whole server that goes.
    assert script.endswith(f"{listing()}; tmux -L oo -f /dev/null kill-server 2>/dev/null; true")


def test_a_session_cut_mid_turn_is_told_what_happened_and_when():
    told = tmux.restarted(
        datetime(2026, 12, 2, 23, 10, tzinfo=UTC), datetime(2026, 12, 3, 15, 4, 59, tzinfo=UTC)
    )
    assert told.startswith(
        "This session was ended at 2026-12-02 23:10 UTC by a routine end-of-day shut down to "
        "save compute, and its environment has been started again at 2026-12-03 15:04 UTC. "
        "Nothing went wrong.\n\nYour last turn was cut off part-way."
    )
    assert "Check the actual state" in told and "in the background is gone" in told
    assert told.endswith("don't continue: say where things stand and wait.")
    assert "{" not in told


def started(script: str, name: str) -> list[str]:
    """What a script that starts sessions again has tmux do for the one called `name`."""
    after = script.split(f"has-session -t ={name} 2>/dev/null || ", 1)[1]
    after = after.split("; tmux -L oo -f /dev/null has-session", 1)[0].split("; sleep ", 1)[0]
    words = shlex.split(after)
    return words[words.index("new-session") :]


def test_reviving_starts_each_session_where_it_left_off_unseen(monkeypatch):
    monkeypatch.setenv("OO_CLAUDE_ARGS", "--verbose")
    again = [
        (Kept("oo-2", "Self | review", session="abc-2", args=("--model", "opus")), "Carry on."),
        (Kept("oo-5", "Claude 5", session="abc-5"), ""),
    ]
    asked = []

    def capture(env_id, command, **_):
        asked.append((env_id, script_of(command)))
        return "oo-2|1||abc-2|[]|Self / review\n"

    monkeypatch.setattr(ssh, "capture", capture)
    back = tmux.revive("env-1", "/workspaces/my repo", again)
    assert [kept.name for kept in back] == ["oo-2"]  # the other didn't come back
    [(env_id, script)] = asked
    assert env_id == "env-1" and script.startswith("cd '/workspaces/my repo' 2>/dev/null; ")
    assert "command -v claude" in script and "command -v tmux" in script
    # What's running is listed once they've had a moment to show they couldn't start.
    assert script.endswith(f"sleep 3; {listing()}; true")
    # One that's already running is left alone, so it can all be asked for twice.
    assert script.count("tmux -L oo -f /dev/null has-session -t =oo-2 2>/dev/null || ") == 1
    words = started(script, "oo-2")
    assert words[:10] == [
        "new-session", "-d", "-s", "oo-2", "-x", "200", "-y", "50", "-c", "/workspaces/my repo",
    ]  # fmt: skip
    assert words[10].startswith("tmux -L oo -f /dev/null set -t '=oo-2:' @oo_args ")
    claude = shlex.split(words[10].partition("; exec ")[2])
    assert claude[:2] == ["claude", "--settings"] and json.loads(claude[2])["hooks"]
    # It resumes its conversation, started as it was the first time, and is told what you say.
    assert claude[3:] == ["--resume", "abc-2", "--verbose", "--model", "opus", "Carry on."]
    assert words[11:] == [
        ";", "set", "-t", "oo-2", "@oo_label", "Self / review",
        ";", "set", "-t", "oo-2", "@oo_session", "abc-2",
    ]  # fmt: skip
    # One with nothing to be told is just resumed.
    runs = started(script, "oo-5")[10]
    assert shlex.split(runs.partition("; exec ")[2])[3:] == ["--resume", "abc-5", "--verbose"]


def test_reviving_can_type_what_a_session_is_told_at_its_prompt_for_you_to_send(monkeypatch):
    monkeypatch.delenv("OO_CLAUDE_ARGS", raising=False)
    again = [
        (Kept("oo-2", "Fix", session="abc-2"), tmux.STOPPED),
        (Kept("oo-5", "Claude 5", session="abc-5"), ""),
    ]
    script = script_of(tmux.reviving_script("/workspaces/repo", again, typed=True))
    # Claude Code is started with nothing to say, and each one this starts is noted.
    for at, name in enumerate(("oo-2", "oo-5")):
        runs = started(script.replace("|| { ", "|| "), name)[10]
        assert shlex.split(runs.partition("; exec ")[2])[3:] == ["--resume", f"abc-{name[-1]}"]
        assert f'new="$new {at} "' in script
    # Once the first says it's at its prompt, or has had long enough to be, it's typed in:
    # on one line, with nothing after it that would send it. The other is told nothing.
    assert "\n" not in tmux.STOPPED
    typing = f"send-keys -t '=oo-2:' -l -- {shlex.quote(tmux.STOPPED)} >/dev/null"
    assert script.count("send-keys") == 1 and typing in script
    waits = "display-message -p -t '=oo-2:' '#{@oo_state}' 2>/dev/null)\" = idle ] && break"
    assert waits in script and script.index(waits) < script.index(typing)
    assert script.index(typing) < script.index("; sleep 3; ")


def test_a_watchs_listings_arrive_whole_and_its_beats_say_nothing():
    sent = [
        "oo-1|1|working|||Fix\n", ".\n", ":\n", "\n", ".\n", "oo-1|1|idle|||Fix\n", "oo-2|1",
    ]  # fmt: skip
    heard = [[(kept.name, kept.state) for kept in found] for found in tmux.frames(sent)]
    # The last hasn't all arrived, so it isn't a listing yet.
    assert heard == [[("oo-1", "working")], []]


def test_a_watch_is_one_ssh_connection_that_hears_when_its_gone_quiet(monkeypatch):
    started = []

    class Process:
        stdout = iter(["oo-1|1|waiting|||Fix\n", ".\n"])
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


@pytest.mark.skipif(not shutil.which("tmux"), reason="needs tmux")
def test_the_real_tmux_ends_sessions_and_starts_them_again_where_they_left_off(
    monkeypatch, tmp_path
):
    """Shutting down and starting up, as far as tmux goes, with a stand-in claude that can't
    find the conversation called `gone`."""
    server = f"oo-test-{uuid.uuid4().hex[:8]}"
    monkeypatch.setattr(tmux, "SERVER", server)
    monkeypatch.setattr(tmux, "SETTLE", 1)
    monkeypatch.delenv("OO_CLAUDE_ARGS", raising=False)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "claude").write_text(
        '#!/bin/sh\ncase "$*" in *"--resume gone"*) exit 1;; esac\n'
        'echo "claude got: $*"\nsleep 60\n'
    )
    (bin_dir / "claude").chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "HOME": str(tmp_path)}

    def run(command: str, **kwargs) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            command, shell=True, capture_output=True, text=True, env=env, timeout=30, **kwargs
        )

    def screen(name: str) -> str:
        shown = ""
        for _ in range(50):  # the stand-in takes a moment to say its piece
            shown = run(f"tmux -L {server} capture-pane -p -J -t {name}").stdout
            if "claude got" in shown:
                break
            time.sleep(0.1)
        return shown

    try:
        args = ("--model", "a|b c")
        for name, label, given in (("oo-1", "Fix", args), ("oo-2", "An earlier oo's", ())):
            started = tmux.attach(str(tmp_path), name, label, args=given)
            run(started.replace("new-session -A", "new-session -d"))
        # The first says which conversation it is as Claude Code would have it say: through
        # its hook, handed what Claude Code hands one. Then that it's in the middle of a turn.
        hooks = json.loads(tmux.hooks("oo-1"))["hooks"]
        handed = json.dumps({"session_id": "abc-1", "transcript_path": "/x/abc-1.jsonl"})
        assert run(hooks["SessionStart"][1]["hooks"][0]["command"], input=handed).returncode == 0
        assert run(hooks["UserPromptSubmit"][0]["hooks"][0]["command"]).returncode == 0
        assert "claude got" in screen("oo-2")
        # The second has no such hook, as one an earlier oo started hasn't. Claude Code keeps
        # a file on each process of its own, which says.
        panes = run(f"tmux -L {server} list-sessions -F '#{{session_name}} #{{pane_pid}}'")
        pid = dict(line.split() for line in panes.stdout.splitlines())["oo-2"]
        (tmp_path / ".claude" / "sessions").mkdir(parents=True)
        told = {"pid": int(pid), "sessionId": "abc-2", "cwd": str(tmp_path)}
        (tmp_path / ".claude" / "sessions" / f"{pid}.json").write_text(json.dumps(told))

        # Ending them all says what each was at the last, and leaves none.
        was = tmux.parse(run(tmux.ending_script()).stdout)
        assert [(k.name, k.label, k.state, k.session, k.args) for k in was] == [
            ("oo-1", "Fix", "working", "abc-1", args),
            ("oo-2", "An earlier oo's", "", "abc-2", ()),
        ]
        assert tmux.parse(run(tmux.listing_script()).stdout) == []

        # Starting them again: each resumes its conversation, started as it first was. One
        # whose conversation can't be found doesn't come back, and isn't listed.
        again = [(was[0], "Carry on."), (was[1], ""), (Kept("oo-3", "Lost", session="gone"), "")]
        back = tmux.parse(run(tmux.reviving_script(str(tmp_path), again)).stdout)
        assert [(k.name, k.label, k.session, k.args) for k in back] == [
            ("oo-1", "Fix", "abc-1", args),
            ("oo-2", "An earlier oo's", "abc-2", ()),
        ]
        first, second = screen("oo-1"), screen("oo-2")
        assert "--resume abc-1 --model a|b c Carry on." in " ".join(first.split())
        assert " ".join(second.split()).endswith("--resume abc-2")
        # Asked again, it starts nothing twice.
        once_more = tmux.parse(run(tmux.reviving_script(str(tmp_path), again)).stdout)
        assert [k.name for k in once_more] == ["oo-1", "oo-2"]

        # Typed, what a session is told waits at its prompt, unsent: Claude Code isn't
        # started with it, and it has no new line in it to send it. The stand-in has no
        # hooks to say it's up, so it's typed in once it's been given long enough. One
        # that was already running is told nothing.
        monkeypatch.setattr(tmux, "READY_FOR", 1)
        told = "Check where\nthings stand."
        typed = [(was[0], told), (Kept("oo-4", "New", session="abc-4"), told)]
        back = tmux.parse(run(tmux.reviving_script(str(tmp_path), typed, typed=True)).stdout)
        assert [k.name for k in back] == ["oo-1", "oo-2", "oo-4"]
        got, typed_in = "", ""
        for _ in range(50):  # what's typed takes a moment to show
            got, _, typed_in = screen("oo-4").strip().rpartition("\n")
            if typed_in.startswith("Check"):
                break
            time.sleep(0.1)
        assert got.rstrip().endswith("--resume abc-4") and "claude got:" in got
        assert typed_in.strip() == "Check where things stand."
        assert "Check where" not in screen("oo-1")
    finally:
        run(f"tmux -L {server} kill-server")
