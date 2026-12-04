from __future__ import annotations

import subprocess

import pytest

from oo import ssh
from oo.ssh import Spot, SshError


@pytest.mark.parametrize(
    ("arg", "spot"),
    [
        ("notes.md", Spot("notes.md")),
        ("login:", Spot("", remote=True, branch="login")),
        ("adam/login-fix:src/a.py", Spot("src/a.py", remote=True, branch="adam/login-fix")),
        (":out.csv", Spot("out.csv", remote=True)),
        ("login:a:b", Spot("a:b", remote=True, branch="login")),
        ("./odd:name", Spot("./odd:name")),
        ("/tmp/odd:name", Spot("/tmp/odd:name")),
        ("~/odd:name", Spot("~/odd:name")),
    ],
)
def test_parse_tells_local_from_remote(arg, spot):
    assert Spot.parse(arg) == spot


@pytest.mark.parametrize(
    ("path", "resolved"),
    [
        ("", "/workspaces/web"),
        ("src/a.py", "/workspaces/web/src/a.py"),
        ("/tmp/x", "/tmp/x"),
        ("~/x", "~/x"),
    ],
)
def test_relative_paths_start_in_the_repo(path, resolved):
    assert Spot(path, remote=True).resolved("/workspaces/web") == resolved


def test_relative_paths_start_at_home_when_the_repo_is_unknown():
    assert Spot("src/a.py", remote=True).resolved("") == "src/a.py"


@pytest.fixture
def ssh_runs(monkeypatch):
    """Fake ssh: a record of each command it was given, along with what came down its stdin."""
    runs: list[tuple[list[str], bytes]] = []
    answer = subprocess.CompletedProcess([], 0, b"", b"")

    def run(args, stdin, **kwargs):
        runs.append((args, stdin.read()))
        return answer

    monkeypatch.setattr(ssh, "binary", lambda name: name)
    monkeypatch.setattr(subprocess, "run", run)
    return runs, answer


def test_put_in_home_makes_the_folder_and_keeps_the_file_private(ssh_runs, tmp_path):
    runs, _ = ssh_runs
    source = tmp_path / "hosts.yml"
    source.write_text("github.com:\n")
    ssh.put_in_home("1234", source, ".config/gh/hosts.yml")
    [(args, sent)] = runs
    assert args[:4] == ["ssh", "-o", "BatchMode=yes", "1234.ona.environment"]
    assert args[4] == (
        'mkdir -p "$HOME"/.config/gh && umask 077 && cat > "$HOME"/.config/gh/hosts.yml'
        ' && chmod 600 "$HOME"/.config/gh/hosts.yml'
    )
    assert sent == b"github.com:\n"


def test_put_in_home_quotes_awkward_paths(ssh_runs, tmp_path):
    runs, _ = ssh_runs
    source = tmp_path / "notes"
    source.write_text("")
    ssh.put_in_home("1234", source, "my notes/to do")
    assert """cat > "$HOME"/'my notes/to do'""" in runs[0][0][4]


def test_put_in_home_says_what_ssh_said_when_it_fails(ssh_runs, tmp_path):
    _, answer = ssh_runs
    answer.returncode, answer.stderr = 255, b"Permission denied (publickey).\n"
    source = tmp_path / "hosts.yml"
    source.write_text("")
    with pytest.raises(SshError) as raised:
        ssh.put_in_home("1234", source, ".config/gh/hosts.yml")
    assert raised.value.hint == "Permission denied (publickey)."


def test_put_in_home_says_when_it_cant_read_the_file(ssh_runs, tmp_path):
    with pytest.raises(SshError, match="Couldn't read"):
        ssh.put_in_home("1234", tmp_path / "missing.yml", ".config/gh/hosts.yml")


@pytest.fixture
def fed_runs(monkeypatch):
    """Fake ssh for feed: a record of each command, along with what it was given on stdin."""
    runs: list[tuple[list[str], bytes]] = []
    answer = subprocess.CompletedProcess([], 0, b"", b"")

    def run(args, input, **kwargs):
        runs.append((args, input))
        return answer

    monkeypatch.setattr(ssh, "binary", lambda name: name)
    monkeypatch.setattr(subprocess, "run", run)
    return runs, answer


def test_feed_runs_the_command_with_the_data_on_stdin(fed_runs):
    runs, _ = fed_runs
    ssh.feed("1234", "cat >/dev/null", b"secret\n", failed="It didn't work.")
    assert runs == [
        (["ssh", "-o", "BatchMode=yes", "1234.ona.environment", "cat >/dev/null"], b"secret\n")
    ]


def test_feed_says_what_you_told_it_to_with_what_the_command_said(fed_runs):
    _, answer = fed_runs
    answer.returncode, answer.stderr = 127, b"bk isn't installed there.\n"
    with pytest.raises(SshError) as raised:
        ssh.feed("1234", "bk", b"secret\n", failed="It didn't work.")
    assert str(raised.value) == "It didn't work."
    assert raised.value.hint == "bk isn't installed there."


def test_feed_gives_up_on_an_environment_that_hangs(fed_runs, monkeypatch):
    def run(args, input, **kwargs):
        raise subprocess.TimeoutExpired(args, 60)

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(SshError, match="too long") as raised:
        ssh.feed("1234", "bk", b"secret\n", failed="It didn't work.")
    assert raised.value.__cause__ is None


def test_fetch_copies_the_evidence_folder_with_scp_when_theres_something_in_it(
    monkeypatch, tmp_path
):
    runs: list[list[str]] = []

    def run(args, **kwargs):
        runs.append(args)
        found = b"report.md\n" if args[0] == "ssh" else b""
        return subprocess.CompletedProcess(args, 0, found, b"")

    monkeypatch.setattr(ssh, "binary", lambda name: name)
    monkeypatch.setattr(subprocess, "run", run)
    dest = tmp_path / "evidence" / "run-1"
    assert ssh.fetch("env-1", "/tmp/oo-evidence/run-1", dest)
    look, copy = runs
    assert look[:4] == ["ssh", "-o", "BatchMode=yes", "env-1.ona.environment"]
    assert "/tmp/oo-evidence/run-1" in look[4]
    assert copy == [
        *("scp", "-O", "-r", "-q", "-o", "BatchMode=yes", "--"),
        *("env-1.ona.environment:/tmp/oo-evidence/run-1", str(dest)),
    ]
    assert dest.parent.is_dir()


def test_fetch_copies_nothing_when_the_folder_is_missing_or_empty(monkeypatch, tmp_path):
    runs: list[list[str]] = []

    def run(args, **kwargs):
        runs.append(args)
        return subprocess.CompletedProcess(args, 0, b"", b"")

    monkeypatch.setattr(ssh, "binary", lambda name: name)
    monkeypatch.setattr(subprocess, "run", run)
    assert not ssh.fetch("env-1", "/tmp/oo-evidence/none", tmp_path / "none")
    assert [args[0] for args in runs] == ["ssh"]
    assert not (tmp_path / "none").exists()


def test_fetch_says_why_a_copy_failed(monkeypatch, tmp_path):
    def run(args, **kwargs):
        if args[0] == "ssh":
            return subprocess.CompletedProcess(args, 0, b"shot.png\n", b"")
        return subprocess.CompletedProcess(args, 1, b"", b"scp: Permission denied")

    monkeypatch.setattr(ssh, "binary", lambda name: name)
    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(SshError, match="Couldn't copy the evidence") as e:
        ssh.fetch("env-1", "/tmp/oo-evidence/x", tmp_path / "x")
    assert e.value.hint == "scp: Permission denied"
