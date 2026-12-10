from __future__ import annotations

import base64
import json
import os
import shlex
import shutil
import subprocess
import threading
import time
import uuid
from datetime import UTC, datetime

import pytest

from oo import headless, ssh, tmux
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
    # …and that its hooks hand it its mail.
    noted = "tmux -L oo -f /dev/null set -t '=oo-2:' {} >/dev/null 2>&1"
    kept = f"{noted.format("@oo_args '[]'")}; {noted.format('@oo_mail 1')}"
    assert words[at + 6].startswith(f"{kept}; exec claude --settings ")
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
    # The first hook of each kind says what the session is doing.
    said = {
        (event, group.get("matcher", "")): group["hooks"][0]["command"]
        for event, groups in settings["hooks"].items()
        for group in groups[:1]
    }
    told = "tmux -L oo -f /dev/null set -t '=oo-2:' @oo_state {} >/dev/null 2>&1"
    # Whenever a conversation starts in it, whatever started it, tmux hears which it is.
    [which] = [hook["command"] for hook in settings["hooks"]["SessionStart"][1]["hooks"]]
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


def test_a_sessions_hooks_hand_it_its_mail_and_let_it_look_and_pass_messages_unasked():
    settings = json.loads(tmux.hooks("oo-2"))
    after, at_the_end = (
        settings["hooks"][event][-1]["hooks"][0]["command"] for event in ("PostToolUse", "Stop")
    )
    assert after.startswith('d="$HOME/.oo/mail/oo-2"; set -- "$d"/new/*.msg; [ -e "$1" ] || exit 0')
    assert '{hookSpecificOutput:{hookEventName:"PostToolUse",additionalContext:$m}}' in after
    assert '{decision:"block",reason:$m}' in at_the_end
    # It may look, pass messages, and commit and push its work. Anything that changes
    # what's running is still judged.
    assert settings["permissions"] == {
        "allow": [
            "Bash(oo guide:*)",
            "Bash(oo me:*)",
            "Bash(oo ls:*)",
            "Bash(oo sessions:*)",
            "Bash(oo said:*)",
            "Bash(oo inbox:*)",
            "Bash(oo send:*)",
            "Bash(oo groups:*)",
            "Bash(oo group:*)",
            "Bash(oo name:*)",
            "Bash(git add:*)",
            "Bash(git commit:*)",
            "Bash(git push:*)",
        ]
    }


@pytest.mark.skipif(not shutil.which("jq"), reason="needs jq")
def test_a_hook_hands_over_the_mail_thats_waiting_as_far_as_claude_code_takes_at_once(tmp_path):
    hook = json.loads(tmux.hooks("oo-2"))["hooks"]["PostToolUse"][-1]["hooks"][0]["command"]
    new, seen = (tmp_path / tmux.MAIL / "oo-2" / part for part in ("new", "seen"))
    new.mkdir(parents=True)

    def run() -> str:
        env = {**os.environ, "HOME": str(tmp_path)}
        done = subprocess.run(hook, shell=True, capture_output=True, text=True, env=env, timeout=20)
        assert done.returncode == 0, done.stderr
        return (
            json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"]
            if done.stdout
            else ""
        )

    assert run() == ""  # with nothing waiting, it says nothing
    # Three are waiting. The first two fit in what Claude Code takes from a hook at once.
    (new / "20261209T100000-1-1.msg").write_text("First.\nIts second line.")
    (new / "20261209T100001-1-1.msg").write_text("B" * 6000)
    (new / "20261209T100002-1-1.msg").write_text("C" * 6000)
    assert run() == "First.\nIts second line.\n\n" + "B" * 6000
    assert sorted(p.name for p in new.iterdir()) == ["20261209T100002-1-1.msg"]
    assert len(list(seen.iterdir())) == 2
    # The third comes at the hook's next turn, and nothing is handed over twice.
    assert run() == "C" * 6000
    assert run() == "" and len(list(seen.iterdir())) == 3
    # One that's longer than that by itself is still handed over.
    (new / "20261209T100003-1-1.msg").write_text("D" * 12000)
    assert run() == "D" * 12000


@pytest.mark.skipif(not (shutil.which("tmux") and shutil.which("jq")), reason="needs tmux and jq")
def test_the_real_tmux_types_a_message_at_a_prompt_and_leaves_it_for_a_session_at_work(
    monkeypatch, tmp_path
):
    server = f"oo-test-{os.getpid()}-mail"
    monkeypatch.setattr(tmux, "SERVER", server)
    monkeypatch.setattr(tmux, "TYPED", 0.1)
    monkeypatch.delenv("OO_CLAUDE_ARGS", raising=False)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "claude").write_text("#!/bin/sh\ncat\n")  # it shows what's typed at it
    (bin_dir / "claude").chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "HOME": str(tmp_path)}

    def run(command: str, **kwargs) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            command, shell=True, capture_output=True, text=True, env=env, timeout=30, **kwargs
        )

    def state(name: str, doing: str) -> None:
        assert run(f"tmux -L {server} set -t '={name}:' @oo_state {doing}").returncode == 0

    try:
        for name in ("oo-1", "oo-2", "oo-3", "oo-4"):
            started = tmux.attach(str(tmp_path), name, f"Agent {name[-1]}")
            run(started.replace("new-session -A", "new-session -d"))
        state("oo-1", "idle")
        state("oo-2", "working")
        state("oo-3", "waiting")  # oo-4 has no hooks to say what it's doing
        said = "[oo message] From: feat-10.\n\nThe API changed; it's `v2` now."
        done = run(tmux.posting_script(skip="oo-3", sender="1111-busy"), input=said)
        assert done.returncode == 0, done.stderr
        assert done.stdout.splitlines() == [
            "oo-1|typed|Agent 1",
            "oo-2|queued|Agent 2",
            "oo-4|unknown|Agent 4",
        ]
        # The one at its prompt had it typed there, all of it, and sent.
        shown = ""
        for _ in range(50):
            shown = run(f"tmux -L {server} capture-pane -p -J -t oo-1").stdout
            if shown.count("it's `v2` now.") == 2:  # as typed, and as the stand-in says it back
                break
            time.sleep(0.1)
        assert shown.count("[oo message] From: feat-10.") == 2
        box = tmp_path / tmux.MAIL
        assert [p.read_text() for p in (box / "oo-1" / "seen").iterdir()] == [said]
        # The one at work has it waiting, and nothing typed at it.
        [waiting] = (box / "oo-2" / "new").iterdir()
        assert waiting.read_text() == said and waiting.suffix == ".msg"
        # Its name says which environment it's from, however that's called by then.
        assert tmux.Mailed("oo-2", waiting.stem, said).sender == "1111-busy"
        assert tmux.Mailed("oo-2", "20261210T090000-1-2", said).sender == ""
        assert "oo message" not in run(f"tmux -L {server} capture-pane -p -t oo-2").stdout
        # Its hooks hand it over the way Claude Code takes more to read after a tool, once.
        hooks = json.loads(tmux.hooks("oo-2"))["hooks"]
        after = hooks["PostToolUse"][-1]["hooks"][0]["command"]
        handed = json.loads(run(after).stdout)
        assert handed == {
            "hookSpecificOutput": {
                "hookEventName": "PostToolUse",
                "additionalContext": said,
            }
        }
        assert run(after).stdout == "" and list((box / "oo-2" / "new").iterdir()) == []
        assert [p.read_text() for p in (box / "oo-2" / "seen").iterdir()] == [said]
        # At the end of a turn, one that's waiting is a reason for the turn to go on.
        (box / "oo-2" / "new" / "20261209T100000-1-1.msg").write_text("Second.")
        at_the_end = hooks["Stop"][-1]["hooks"][0]["command"]
        assert json.loads(run(at_the_end).stdout) == {"decision": "block", "reason": "Second."}
    finally:
        run(f"tmux -L {server} kill-server")


def test_attach_hands_claude_a_prompt_and_your_arguments(monkeypatch):
    monkeypatch.setenv("OO_CLAUDE_ARGS", "--model opus")
    script = script_of(tmux.attach("", "oo-1", "Fix", "Fix Sam's build; rm -rf nothing"))
    # tmux gives its one argument to a shell, which must see the prompt as one word.
    # It's in auto mode unless something after says otherwise.
    asked = "Fix Sam's build; rm -rf nothing"
    assert claude_in(script) == ["claude", "--permission-mode", "auto", "--model", "opus", asked]


def test_attach_adds_arguments_of_the_sessions_own_after_yours(monkeypatch):
    monkeypatch.setenv("OO_CLAUDE_ARGS", "--model opus")
    script = script_of(tmux.attach("", "oo-1", "Fix", "Fix it", ("--model", "my model")))
    mine = ["--model", "opus", "--model", "my model", "Fix it"]
    assert claude_in(script) == ["claude", "--permission-mode", "auto", *mine]
    assert tmux.command("env-1", "", "oo-1", "Fix", "Fix it", ["--verbose"])[-1] == tmux.attach(
        "", "oo-1", "Fix", "Fix it", ["--verbose"]
    )


def test_without_tmux_claude_still_runs_and_says_it_wont_last(monkeypatch):
    monkeypatch.delenv("OO_CLAUDE_ARGS", raising=False)
    script = script_of(tmux.attach("/w", "oo-1", "x"))
    # It goes without its hooks, which would have nowhere to keep its state.
    assert (
        f"|| {{ echo {shlex.quote(tmux.NO_TMUX)}; exec claude --permission-mode auto "
        f"--settings {shlex.quote(headless.SETTINGS)}; }}; " in script
    )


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
    assert claude[3:5] == ["--permission-mode", "auto"]
    assert claude[5:] == ["--resume", "abc-2", "--verbose", "--model", "opus", "Carry on."]
    assert words[11:] == [
        ";", "set", "-t", "oo-2", "@oo_label", "Self / review",
        ";", "set", "-t", "oo-2", "@oo_session", "abc-2",
    ]  # fmt: skip
    # One with nothing to be told is just resumed.
    runs = started(script, "oo-5")[10]
    assert shlex.split(runs.partition("; exec ")[2])[5:] == ["--resume", "abc-5", "--verbose"]


def test_a_watchs_listings_arrive_whole_and_its_beats_say_nothing():
    sent = [
        "oo-1|1|working|||Fix\n", ".\n", ":\n", "\n", ".\n", "oo-1|1|idle|||Fix\n", "oo-2|1",
    ]  # fmt: skip
    heard = [[(kept.name, kept.state) for kept in found] for found in tmux.frames(sent)]
    # The last hasn't all arrived, so it isn't a listing yet.
    assert heard == [[("oo-1", "working")], []]


def test_a_watch_tells_of_messages_between_its_listings_each_as_it_arrives():
    packed = base64.b64encode("Héllo.\n\nTwo lines.".encode()).decode()
    sent = [
        "oo-1|1|working|||Fix\n",
        f"MAIL|oo-2|20261209T101500-7-9|{packed}\n",
        ".\n",
        "MAIL|oo-2|20261209T101501-7-9|not base64!\n",  # what can't be read is passed over
        "MAIL|elsewhere|20261209T101502-7-9|aGk=\n",
        "MAIL|oo-3|some-name|aGk=\n",
        ".\n",
    ]
    told: list[tmux.Mailed] = []
    heard = [[kept.name for kept in found] for found in tmux.frames(sent, told.append)]
    assert heard == [["oo-1"], []]  # a message is no part of a listing
    assert told == [
        tmux.Mailed("oo-2", "20261209T101500-7-9", "Héllo.\n\nTwo lines."),
        tmux.Mailed("oo-3", "some-name", "hi"),
    ]
    # When it was sent is in its name, in UTC. A name that doesn't say leaves it unknown.
    assert told[0].when == datetime(2026, 12, 9, 10, 15, tzinfo=UTC) and told[1].when is None
    # With nobody to tell, they're passed over.
    assert len(list(tmux.frames(sent))) == 2


def test_the_real_watch_tells_of_the_last_messages_from_before_and_each_new_one_once(
    monkeypatch, tmp_path
):
    """The watch's own script, over a folder of messages, with no tmux server to list."""
    monkeypatch.setattr(tmux, "SERVER", f"oo-test-{uuid.uuid4().hex[:8]}")
    monkeypatch.setattr(tmux, "BACKLOG", 2)
    monkeypatch.setattr(tmux, "WATCH_EVERY", 0.2)
    mail = tmp_path / tmux.MAIL
    for box in ("oo-1/new", "oo-1/seen", "oo-2/new", "oo-2/seen"):
        (mail / box).mkdir(parents=True)
    (mail / "oo-1/seen/20261209T100000-1-1.msg").write_text("Too long ago to tell of.")
    (mail / "oo-2/seen/20261209T100100-1-1.msg").write_text("Read already.")
    (mail / "oo-1/new/20261209T100200-1-1.msg").write_text("Still waiting.\n\nIn two parts.")
    env = {**os.environ, "HOME": str(tmp_path)}
    watching = subprocess.Popen(
        tmux.watching_script(), shell=True, stdout=subprocess.PIPE, text=True, env=env
    )
    assert watching.stdout
    told: list[tmux.Mailed] = []
    heard = tmux.frames(watching.stdout, told.append)
    try:
        assert next(heard) == []
        # The last two from before it began, oldest first, whether they've been read or not.
        assert [(m.session, m.text) for m in told] == [
            ("oo-2", "Read already."),
            ("oo-1", "Still waiting.\n\nIn two parts."),
        ]
        # A new one is told of as it's left, and not again when its session has read it.
        threading.Thread(target=lambda: list(heard), daemon=True).start()
        (mail / "oo-2/new/20261209T100300-1-1.msg").write_text("A new one.")
        deadline = time.monotonic() + 20
        while len(told) < 3 and time.monotonic() < deadline:
            time.sleep(0.1)
        (mail / "oo-2/new/20261209T100300-1-1.msg").rename(
            mail / "oo-2/seen/20261209T100300-1-1.msg"
        )
        (mail / "oo-1/seen/20261209T100400-1-1.msg").write_text("Typed at its prompt.")
        while len(told) < 4 and time.monotonic() < deadline:
            time.sleep(0.1)
        assert [m.text for m in told[2:]] == ["A new one.", "Typed at its prompt."]
    finally:
        watching.kill()
        watching.wait()


def test_the_real_watch_first_deletes_what_was_handed_over_before_it_was_cleared(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(tmux, "SERVER", f"oo-test-{uuid.uuid4().hex[:8]}")
    mail = tmp_path / tmux.MAIL
    for box in ("oo-1/new", "oo-1/seen", "person/seen"):
        (mail / box).mkdir(parents=True)
    (mail / "oo-1/seen/20261209T100000-1-1.msg").write_text("Had.")
    (mail / "person/seen/20261209T100100-1-1.msg").write_text("For you.")
    (mail / "oo-1/new/20261209T100200-1-1.msg").write_text("On its way.")
    (mail / "person/seen/20261209T101500-1-1.msg").write_text("In the second it was cleared.")
    (mail / "oo-1/seen/20261209T103000-1-1.msg").write_text("Since.")
    env = {**os.environ, "HOME": str(tmp_path)}
    cleared = datetime(2026, 12, 9, 10, 15, 0, 500, tzinfo=UTC)
    watching = subprocess.Popen(
        tmux.watching_script(cleared), shell=True, stdout=subprocess.PIPE, text=True, env=env
    )
    assert watching.stdout
    told: list[tmux.Mailed] = []
    try:
        assert next(tmux.frames(watching.stdout, told.append)) == []
    finally:
        watching.kill()
        watching.wait()
    # What hasn't reached its session yet is left to, and goes the next time.
    assert [m.text for m in told] == ["On its way.", "In the second it was cleared.", "Since."]
    left = sorted(path.name for path in mail.rglob("*.msg"))
    assert left == [
        "20261209T100200-1-1.msg", "20261209T101500-1-1.msg", "20261209T103000-1-1.msg",
    ]  # fmt: skip
    (mail / "oo-1/new/20261209T100200-1-1.msg").rename(mail / "oo-1/seen/20261209T100200-1-1.msg")
    done = subprocess.run(tmux.forgetting_script(cleared), shell=True, env=env, check=True)
    assert done.returncode == 0
    assert sorted(path.name for path in mail.rglob("*.msg")) == left[1:]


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


SIGN_IN_SCREEN = """\
 Claude Code can be used with your Claude subscription or billed based on API usage through
 your Console account.

 Select login method:

 > 1. Claude account with subscription · Individual, Team, or Enterprise
   2. Anthropic Console account · API usage billing
"""
FIRST_RUN_SCREEN = """\
 Let's get started.

 Choose the text style that looks best with your terminal
 To change this later, run /theme
"""
# As a narrow screen breaks it: in the middle of what it's known by.
TRUST_SCREEN = """\
 Accessing workspace:

 /workspaces/widgets

 Quick safety check: Is this a project you created or one
 you trust? (Like your own code, a well-known open source project, or work from your team).
"""


@pytest.mark.parametrize(
    ("screen", "stop"),
    [
        (SIGN_IN_SCREEN, tmux.SIGN_IN),
        (FIRST_RUN_SCREEN, tmux.SET_UP),
        (TRUST_SCREEN, tmux.TRUST),
        ("> \n  ⏵⏵ auto mode on (shift+tab to cycle)\n", ""),
        ("", ""),
    ],
)
def test_a_screen_of_claude_codes_own_is_known_by_what_it_says(screen, stop):
    assert tmux.stopped_at(screen) == stop


def test_stops_looks_only_at_the_sessions_that_have_yet_to_begin(monkeypatch):
    asked = []

    def capture(env_id, command, **how):
        asked.append((env_id, command))
        return f"\x1eoo-2\n{SIGN_IN_SCREEN}\x1eoo-3\n> \n\x1eoo-4\n"

    monkeypatch.setattr(ssh, "capture", capture)
    kept = [Kept("oo-1", "One", state="idle"), Kept("oo-2", "Two"), Kept("oo-3", "Three")]
    # One at Claude Code's prompt with no state is one an earlier oo started: it's stopped
    # at nothing.
    assert tmux.stops("env-1", [*kept, Kept("oo-4", "Four")]) == {"oo-2": tmux.SIGN_IN}
    assert asked == [("env-1", tmux.screens_script(["oo-2", "oo-3", "oo-4"]))]
    # With every one of them begun, there's nothing to ask.
    assert tmux.stops("env-1", kept[:1]) == {} and len(asked) == 1


@pytest.mark.skipif(not shutil.which("tmux"), reason="needs tmux")
def test_the_real_tmux_shows_what_a_session_is_stopped_at(monkeypatch, tmp_path):
    server = f"oo-test-{uuid.uuid4().hex[:8]}"
    monkeypatch.setattr(tmux, "SERVER", server)
    monkeypatch.delenv("OO_CLAUDE_ARGS", raising=False)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    # It asks how to sign in when it's asked to, and otherwise just sits at a prompt.
    (bin_dir / "claude").write_text(
        '#!/bin/sh\ncase "$*" in *"sign in"*) echo " Select login method:";; '
        '*) echo "ready";; esac\nsleep 60\n'
    )
    (bin_dir / "claude").chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "HOME": str(tmp_path)}

    def run(command: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            command, shell=True, capture_output=True, text=True, env=env, timeout=20
        )

    def capture(env_id, command, **how):
        return run(command).stdout

    monkeypatch.setattr(ssh, "capture", capture)
    try:
        for name, asked in (("oo-1", "sign in"), ("oo-2", "work")):
            started = tmux.attach(str(tmp_path), name, name, asked)
            run(started.replace("new-session -A", "new-session -d"))
        found: dict[str, str] = {}
        for _ in range(50):  # the stand-ins take a moment to say their piece
            found = tmux.screens("env-1", ["oo-1", "oo-2", "oo-9"])
            if "Select login method" in found["oo-1"] and "ready" in found["oo-2"]:
                break
            time.sleep(0.1)
        assert list(found) == ["oo-1", "oo-2", "oo-9"] and found["oo-9"].strip() == ""
        kept = tmux.parse(run(tmux.listing_script()).stdout)
        assert [k.begun for k in kept] == [False, False]
        assert tmux.stops("env-1", kept) == {"oo-1": tmux.SIGN_IN}
    finally:
        run(f"tmux -L {server} kill-server")


@pytest.mark.skipif(not shutil.which("tmux"), reason="needs tmux")
def test_the_real_tmux_keeps_lists_and_ends_sessions(monkeypatch, tmp_path):
    """The shell oo sends, run here against a tmux server of its own, with a stand-in claude."""
    server = f"oo-test-{uuid.uuid4().hex[:8]}"
    monkeypatch.setattr(tmux, "SERVER", server)
    monkeypatch.delenv("OO_CLAUDE_ARGS", raising=False)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    # It says what it was given, but for its settings, which would fill the screen.
    (bin_dir / "claude").write_text('#!/bin/sh\nshift 2\necho "claude got: $*"\nsleep 60\n')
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
        assert "claude got: --permission-mode auto Fix it" in shown
        # It has no state until a hook gives it one, which the hooks do just as they're written.
        assert kept.state == ""
        hook = json.loads(tmux.hooks("oo-1"))["hooks"]["PermissionRequest"][0]["hooks"][0]
        assert run(hook["command"], timeout=20).returncode == 0
        [kept] = tmux.parse(run(tmux.listing_script(), timeout=20).stdout)
        assert (kept.state, kept.label) == ("waiting", "Fix / the build")
        # A watch says so too, and again when the session ends.
        monkeypatch.setattr(tmux, "BEAT_AFTER", 1)
        monkeypatch.setattr(tmux, "WATCH_EVERY", 0.2)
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
    monkeypatch.setattr(tmux, "SETTLE", 0.3)
    monkeypatch.setattr(tmux, "TYPED", 0.1)
    monkeypatch.delenv("OO_CLAUDE_ARGS", raising=False)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "claude").write_text(
        '#!/bin/sh\ncase "$*" in *"--resume gone"*) exit 1;; esac\n'
        'shift 2\necho "claude got: $*"\nsleep 60\n'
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

    finally:
        run(f"tmux -L {server} kill-server")


def test_starting_starts_a_new_session_unseen_and_then_lists_whats_there(monkeypatch):
    monkeypatch.setenv("OO_CLAUDE_ARGS", "--verbose")
    asked = []

    def capture(env_id, command, **_):
        asked.append((env_id, script_of(command)))
        return "oo-1|1|idle|abc-1|[]|Claude 1\noo-3|2|||[]|Fix / it\n"

    monkeypatch.setattr(ssh, "capture", capture)
    there = tmux.start(
        "env-1", "/workspaces/my repo", "oo-3", "Fix | it", "Fix it", ("--model", "opus")
    )
    assert [kept.name for kept in there] == ["oo-1", "oo-3"]
    [(env_id, script)] = asked
    assert env_id == "env-1"
    assert script.startswith("cd '/workspaces/my repo' 2>/dev/null; ")
    assert "command -v claude" in script and "command -v tmux" in script
    words = shlex.split(script[script.index("tmux -L oo -f /dev/null start-server") :])
    at = words.index("new-session")
    # -d starts it with nobody looking, and without -A a name that's taken fails.
    assert words[at : at + 10] == [
        *("new-session", "-d", "-s", "oo-3", "-x", "200", "-y", "50"),
        *("-c", "/workspaces/my repo"),
    ]
    runs = words[at + 10]
    assert runs.endswith("--verbose --model opus 'Fix it'")
    assert "exec claude --settings " in runs
    assert "@oo_label 'Fix / it' || exit 1; sleep 3; " in script
    # Which conversation it's in is its hooks' to say, once Claude Code has started one.
    assert f"set -t oo-3 {tmux.SESSION}" not in script


def test_listing_the_sessions_in_an_environment(monkeypatch):
    monkeypatch.setattr(
        ssh, "capture", lambda env_id, command, **_: "oo-2|5|working|abc|[]|Self-review\n"
    )
    [kept] = tmux.sessions("env-1")
    assert (kept.name, kept.label, kept.state, kept.session) == (
        *("oo-2", "Self-review"),
        *("working", "abc"),
    )


def test_telling_types_only_at_a_session_thats_back_at_its_prompt():
    script = script_of(tmux.telling_script("oo-2", wait=30))
    # What's to be said is taken off stdin before anything else can read it.
    assert script.startswith("said=$(cat); ")
    assert "has-session -t =oo-2 2>/dev/null || { echo gone; exit 0; }" in script
    assert "state=$(tmux -L oo -f /dev/null show-options -t '=oo-2:' -qv @oo_state" in script
    assert "left=30; while :; do " in script
    assert '[ "$state" = idle ] && break; ' in script
    assert '[ "$left" -le 0 ] && { echo "${state:-unknown}"; exit 0; }; ' in script
    typed = script[script.index('printf %s "$said"') :]
    # Pasted as from a clipboard, so that a new line in it doesn't send it early.
    assert typed == (
        'printf %s "$said" | tmux -L oo -f /dev/null load-buffer -b oo-tell-oo-2 - && '
        "tmux -L oo -f /dev/null paste-buffer -p -d -b oo-tell-oo-2 -t '=oo-2:' && "
        "sleep 0.5 && tmux -L oo -f /dev/null send-keys -t '=oo-2:' Enter && echo sent"
    )


def test_telling_a_session_whatever_its_doing_doesnt_wait():
    script = script_of(tmux.telling_script("oo-2", wait=30, whatever=True))
    assert "while" not in script and "@oo_state" not in script
    assert "has-session -t =oo-2 2>/dev/null || { echo gone; exit 0; }" in script
    assert script.endswith("&& echo sent")


def test_telling_gives_what_to_say_on_stdin_and_time_to_wait(monkeypatch):
    asked = []

    def capture(env_id, command, **given):
        asked.append((env_id, given["data"], given["timeout"]))
        return "working\n"

    monkeypatch.setattr(ssh, "capture", capture)
    assert tmux.tell("env-1", "oo-2", "Carry on.\nPlease.", wait=40) == tmux.WORKING
    assert asked == [("env-1", b"Carry on.\nPlease.", 100)]


@pytest.mark.skipif(not shutil.which("tmux"), reason="needs tmux")
def test_the_real_tmux_starts_a_session_unseen_and_types_at_its_prompt(monkeypatch, tmp_path):
    """Starting a session and telling it something, as far as tmux goes, with a stand-in
    claude that asks for pastes to be marked and keeps what's typed at it."""
    server = f"oo-test-{uuid.uuid4().hex[:8]}"
    monkeypatch.setattr(tmux, "SERVER", server)
    monkeypatch.setattr(tmux, "SETTLE", 0.3)
    monkeypatch.setattr(tmux, "TYPED", 0.1)
    monkeypatch.delenv("OO_CLAUDE_ARGS", raising=False)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "claude").write_text(
        f"#!/bin/sh\nprintf '\\033[?2004h'\ncat > {shlex.quote(str(tmp_path / 'typed'))}\n"
    )
    (bin_dir / "claude").chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "HOME": str(tmp_path)}
    env.pop("TMUX", None)

    def run(command: str, said: str | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            command, shell=True, capture_output=True, text=True, env=env, timeout=30, input=said
        )

    def state(to: str) -> None:
        run(f"tmux -L {server} set -t '=oo-1:' {tmux.STATE} {to}")

    try:
        started = run(tmux.starting_script(str(tmp_path), "oo-1", "Fix | it", "Fix it"))
        [kept] = tmux.parse(started.stdout)
        assert (kept.name, kept.label, kept.state) == ("oo-1", "Fix / it", "")
        # The name's taken now, so another of it starts nothing.
        again = run(tmux.starting_script(str(tmp_path), "oo-1", "Another"))
        assert again.returncode == 1 and "duplicate session" in again.stderr
        assert len(tmux.parse(run(tmux.listing_script()).stdout)) == 1

        # Nothing is typed at one that isn't known to be at its prompt, or that isn't there.
        assert run(tmux.telling_script("oo-1"), "Too soon").stdout == "unknown\n"
        state(tmux.WAITING)
        assert run(tmux.telling_script("oo-1"), "Too soon").stdout == "waiting\n"
        assert run(tmux.telling_script("oo-9"), "Nobody home").stdout == "gone\n"
        state(tmux.IDLE)
        said = "Carry on.\nIt's $HOME's \"turn\" — ünïcode and all.\n"
        assert run(tmux.telling_script("oo-1"), said).stdout == "sent\n"
        run(f"tmux -L {server} send-keys -t '=oo-1:' C-d")
        typed = ""
        for _ in range(50):  # the stand-in takes a moment to put it away
            typed = (tmp_path / "typed").read_text()
            if typed:
                break
            time.sleep(0.1)
        # All of it, as one paste, and then sent.
        assert typed == ("\x1b[200~Carry on.\nIt's $HOME's \"turn\" — ünïcode and all.\x1b[201~\n")
    finally:
        run(f"tmux -L {server} kill-server")
