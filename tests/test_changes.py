from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from oo import changes, ssh
from oo.changes import Changes


def git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=Sam", "-c", "user.email=sam@example.com", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


@pytest.fixture
def repo(tmp_path) -> Path:
    """A repo with a main, and a branch off it with a commit and some uncommitted work."""
    repo = tmp_path / "my repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "a.py").write_text("one\n")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "start")
    git(repo, "switch", "-q", "-c", "sam/feat")
    (repo / "a.py").write_text("one\ntwo\n")
    git(repo, "commit", "-q", "-am", "add two")
    (repo / "a.py").write_text("one\ntwo\nthree\n")
    (repo / "new.py").write_text("fresh\n")
    return repo


def report(repo: Path, base: str = "main") -> Changes:
    """Run the script here, as the environment's shell would over ssh."""
    done = subprocess.run(
        changes.script(str(repo), base), shell=True, capture_output=True, text=True, check=True
    )
    return changes.parse(done.stdout)


def test_reports_commits_and_uncommitted_work_since_main(repo):
    found = report(repo)
    assert len(found.base) == 40
    assert [line.split(" ", 1)[1] for line in found.commits] == ["add two"]
    assert found.files == (" M a.py", "?? new.py")
    assert "a.py" in found.stat and "2 insertions" in found.stat
    assert "+two" in found.diff and "+three" in found.diff
    assert not found.cut and not found.empty


def test_nothing_changed_on_main_itself(repo):
    git(repo, "stash", "-q", "--include-untracked")
    git(repo, "switch", "-q", "main")
    assert report(repo).empty


def test_without_a_main_to_compare_with_only_uncommitted_work_shows(repo):
    found = report(repo, base="no-such-branch")
    assert found.base == "" and found.commits == ()
    assert "+three" in found.diff and "+two" not in found.diff


def test_a_long_diff_is_cut_short_and_says_so(repo, monkeypatch):
    monkeypatch.setattr(changes, "MAX_DIFF", 80)
    found = report(repo)
    assert found.cut and len(found.diff.encode()) <= 80


def test_a_folder_that_isnt_there_fails(tmp_path):
    done = subprocess.run(changes.script(str(tmp_path / "nope")), shell=True, capture_output=True)
    assert done.returncode == 1


def test_parse_takes_a_diff_that_looks_like_a_marker_in_its_stride():
    found = changes.parse(
        "@@oo base abc\n@@oo commits\n1a2b3c fix\n@@oo files\n@@oo stat\n"
        "@@oo diff\n+line\n@@oo commits\n+more\n"
    )
    assert found.commits == ("1a2b3c fix",)
    assert found.diff == "+line\n@@oo commits\n+more"


def test_the_fingerprint_follows_the_changes():
    one = Changes(commits=("a fix",), diff="+x")
    assert one.fingerprint == Changes(commits=("a fix",), diff="+x", stat="whatever").fingerprint
    assert one.fingerprint != Changes(commits=("a fix",), diff="+y").fingerprint


def test_fetch_asks_over_ssh_in_the_repo(monkeypatch):
    asked = []

    def capture(env_id, command, *, failed, timeout):
        asked.append((env_id, command))
        return "@@oo base abc\n@@oo diff\n+x\n"

    monkeypatch.setattr(ssh, "capture", capture)
    assert changes.fetch("env-1", "/workspaces/widgets").diff == "+x"
    assert asked == [("env-1", changes.script("/workspaces/widgets"))]
    with pytest.raises(ssh.SshError):
        changes.fetch("env-1", "")


def test_counts_the_commits_no_branch_on_the_remote_has(repo, tmp_path):
    # With no remote at all, none of its commits are anywhere else.
    assert report(repo).unpushed == 2
    git(tmp_path, "init", "-q", "--bare", "remote.git")
    git(repo, "remote", "add", "origin", str(tmp_path / "remote.git"))
    git(repo, "push", "-q", "origin", "main")
    found = report(repo)
    assert found.unpushed == 1 and found.local == "1 commit to push and 2 uncommitted files"
    git(repo, "push", "-q", "origin", "sam/feat")
    found = report(repo)
    assert found.unpushed == 0 and found.local == "2 uncommitted files"
    git(repo, "stash", "-q", "--include-untracked")
    assert report(repo).local == ""
