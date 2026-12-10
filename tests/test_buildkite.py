from __future__ import annotations

import json
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from oo import buildkite, ssh
from oo.buildkite import BuildkiteError, Login

NOW = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)


@pytest.fixture
def bk(monkeypatch):
    """Fake bk: a record of what it was asked, and an answer to change as each test needs."""
    asked: list[list[str]] = []
    answer = subprocess.CompletedProcess(
        [],
        0,
        json.dumps(
            {
                "access_token": "bkua_secret",
                "expires_at": "2026-11-24T20:00:00.123456789Z",
                "organization_slug": "acme",
            }
        ),
        "",
    )

    def run(args, **kwargs):
        asked.append(args)
        return answer

    monkeypatch.setattr(shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(subprocess, "run", run)
    return asked, answer


def test_login_asks_bk_for_its_token_org_and_expiry(bk):
    asked, _ = bk
    login = buildkite.login()
    assert asked == [["/bin/bk", "auth", "token", "--json"]]
    assert (login.token, login.org) == ("bkua_secret", "acme")
    assert login.expires == datetime(2026, 11, 24, 20, 0, 0, 123456, tzinfo=UTC)


def test_login_takes_a_token_that_never_expires(bk):
    _, answer = bk
    answer.stdout = json.dumps(
        {"access_token": "bkua_secret", "expires_at": None, "organization_slug": "acme"}
    )
    login = buildkite.login()
    assert login.expires is None
    assert login.expiry() == ""


def test_login_asks_a_bk_from_before_it_took_json_for_the_token_and_then_the_rest(monkeypatch):
    asked: list[list[str]] = []
    status = {"organization_slug": "acme", "token": {"expires_at": "2026-11-24T20:00:00Z"}}
    says = {
        ("auth", "token", "--json"): (1, "bkua_secret\n" * 27, "Error: unknown flag --json\n"),
        ("auth", "token"): (0, "bkua_secret\n", ""),
        ("auth", "status"): (0, json.dumps(status), ""),
    }

    def run(args, **kwargs):
        asked.append(args)
        return subprocess.CompletedProcess(args, *says[tuple(args[1:])])

    monkeypatch.setattr(shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(subprocess, "run", run)
    login = buildkite.login()
    assert [args[1:] for args in asked] == [list(args) for args in says]
    assert (login.token, login.org) == ("bkua_secret", "acme")
    assert login.expires == datetime(2026, 11, 24, 20, 0, tzinfo=UTC)
    # One that's signed out says so when it's asked what it's signed in as.
    says[("auth", "status")] = (1, "", "Error: token is no longer valid\n")
    with pytest.raises(BuildkiteError) as raised:
        buildkite.login()
    assert raised.value.hint == "Error: token is no longer valid"
    assert "bkua_secret" not in f"{raised.value} {raised.value.hint}"


def test_login_never_shows_its_token():
    assert "bkua_secret" not in repr(Login("bkua_secret", "acme"))


def test_login_needs_bk(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    with pytest.raises(BuildkiteError, match="bk isn't installed"):
        buildkite.login()


def test_login_says_what_bk_said_when_youre_signed_out(bk):
    _, answer = bk
    answer.returncode = 1
    answer.stdout = ""
    answer.stderr = "Error: no token found; run `bk auth login` to authenticate\n"
    with pytest.raises(BuildkiteError) as raised:
        buildkite.login()
    assert raised.value.hint == "Error: no token found; run `bk auth login` to authenticate"


@pytest.mark.parametrize(
    "printed",
    ["", "not json", "[]", '{"access_token": "bkua_secret"}', '{"organization_slug": "acme"}'],
)
def test_login_wont_guess_from_an_answer_it_cant_read(bk, printed):
    _, answer = bk
    answer.stdout = printed
    with pytest.raises(BuildkiteError) as raised:
        buildkite.login()
    assert "bkua_secret" not in f"{raised.value} {raised.value.hint}"


def test_login_gives_up_on_a_bk_that_hangs(bk, monkeypatch):
    def run(args, **kwargs):
        raise subprocess.TimeoutExpired(args, 60, output="bkua_secret")

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(BuildkiteError, match="too long") as raised:
        buildkite.login()
    assert raised.value.__cause__ is None


@pytest.mark.parametrize(
    ("left", "says"),
    [
        (timedelta(seconds=-1), "already expired"),
        (timedelta(seconds=20), "expires in 1m"),
        (timedelta(minutes=59), "expires in 59m"),
        (timedelta(hours=8), "expires in 8h"),
        (timedelta(hours=47), "expires in 47h"),
        (timedelta(days=30), "expires in 30d"),
    ],
)
def test_expiry_says_how_long_is_left(left, says):
    assert Login("bkua_secret", "acme", NOW + left).expiry(NOW) == says


def test_sign_in_command_reads_the_token_from_stdin_and_checks_it_stuck():
    command = buildkite.sign_in_command("acme")
    assert command.startswith("sh -c '")
    assert 'bk auth login --org acme --token "$token" >/dev/null' in command
    assert "IFS= read -r token" in command
    assert "bk auth token --org acme >/dev/null" in command


def test_sign_in_command_quotes_what_the_shell_would_read(tmp_path):
    command = buildkite.sign_in_command("a; rm -rf ~")
    assert "--org a; rm" not in command
    # Run for real where sh is the only program to find: the quoting holds, and it stops at
    # the first line for want of bk.
    (tmp_path / "sh").symlink_to("/bin/sh")
    done = subprocess.run(
        ["/bin/sh", "-c", command],
        env={"PATH": str(tmp_path)},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    assert (done.returncode, done.stderr.strip()) == (127, "bk isn't installed there.")


@pytest.fixture
def fed(monkeypatch):
    """Fake ssh.feed: a record of what would have gone to each environment."""
    sent: list[tuple[str, str, bytes]] = []
    monkeypatch.setattr(
        ssh, "feed", lambda env_id, command, data, failed: sent.append((env_id, command, data))
    )
    return sent


def test_sign_in_sends_the_token_down_stdin_and_never_in_the_command(fed):
    buildkite.sign_in("1234", Login("bkua_secret", "acme"))
    [(env_id, command, data)] = fed
    assert env_id == "1234"
    assert command == buildkite.sign_in_command("acme")
    assert "bkua_secret" not in command
    assert data == b"bkua_secret\n"


def test_sign_in_keeps_the_token_out_of_what_went_wrong(monkeypatch):
    def feed(env_id, command, data, failed):
        raise ssh.SshError(failed, hint="unexpected argument bkua_secret")

    monkeypatch.setattr(ssh, "feed", feed)
    with pytest.raises(ssh.SshError) as raised:
        buildkite.sign_in("1234", Login("bkua_secret", "acme"))
    assert str(raised.value) == "bk wouldn't sign in there."
    assert raised.value.hint == "unexpected argument <token>"


def tended(keeper: buildkite.Keeper, *args, **kwargs) -> buildkite.Kept:
    """A round of tending that's expected to have done something."""
    kept = keeper.tend(*args, **kwargs)
    assert kept is not None
    return kept


@pytest.fixture
def keeping(monkeypatch):
    """Fake bk and ssh for a Keeper: the login bk hands out, and who got signed in with what."""
    state: dict[str, Any] = {"login": Login("tok-1", "acme", NOW + timedelta(hours=1)), "asked": 0}
    signed: list[tuple[str, str]] = []
    refuse: set[str] = set()

    def login():
        state["asked"] += 1
        if state["login"] is None:
            raise BuildkiteError("bk has no token to give.")
        return state["login"]

    def sign_in(env_id, login):
        if env_id in refuse:
            raise ssh.SshError("bk wouldn't sign in there.", hint="bk isn't installed there.")
        signed.append((env_id, login.token))

    monkeypatch.setattr(buildkite, "login", login)
    monkeypatch.setattr(buildkite, "sign_in", sign_in)
    monkeypatch.setattr(shutil, "which", lambda name: f"/bin/{name}")
    return state, signed, refuse


def test_keeper_signs_in_every_running_environment_once(keeping):
    state, signed, _ = keeping
    keeper = buildkite.Keeper()
    prepared: list[str] = []
    kept = tended(keeper, ["a", "b"], prepare=prepared.append, now=NOW)
    assert kept.signed_in == ("a", "b") and not kept.renewed and not kept.failed
    assert signed == [("a", "tok-1"), ("b", "tok-1")]
    assert prepared == ["a", "b"]
    assert keeper.tend(["a", "b"], now=NOW + timedelta(minutes=30)) is None
    assert state["asked"] == 1


def test_keeper_renews_everywhere_as_soon_as_the_token_expires(keeping):
    state, signed, _ = keeping
    keeper = buildkite.Keeper()
    keeper.tend(["a", "b"], now=NOW)
    state["login"] = Login("tok-2", "acme", NOW + timedelta(hours=2))
    assert keeper.tend(["a", "b"], now=NOW + timedelta(minutes=59)) is None
    kept = tended(keeper, ["a", "b"], now=NOW + timedelta(hours=1))
    assert kept.renewed and kept.signed_in == ("a", "b") and kept.login == state["login"]
    assert signed[2:] == [("a", "tok-2"), ("b", "tok-2")]


def test_keeper_waits_when_bk_hands_back_the_expired_token(keeping):
    state, signed, _ = keeping
    keeper = buildkite.Keeper()
    keeper.tend(["a"], now=NOW)
    later = NOW + timedelta(hours=1)
    assert keeper.tend(["a"], now=later) is None
    assert keeper.tend(["a"], now=later + timedelta(seconds=5)) is None
    assert state["asked"] == 2  # it left bk alone for a moment
    state["login"] = Login("tok-2", "acme", NOW + timedelta(hours=2))
    kept = tended(keeper, ["a"], now=later + timedelta(seconds=31))
    assert kept.renewed and signed[-1] == ("a", "tok-2")


def test_keeper_signs_in_an_environment_that_starts_or_comes_back(keeping):
    _, signed, _ = keeping
    keeper = buildkite.Keeper()
    keeper.tend(["a"], now=NOW)
    assert tended(keeper, ["a", "b"], now=NOW).signed_in == ("b",)
    assert keeper.tend(["b"], now=NOW) is None
    # bk in an environment forgets its token when it stops, so a comes back needing it again.
    assert tended(keeper, ["a", "b"], now=NOW).signed_in == ("a",)
    assert signed == [("a", "tok-1"), ("b", "tok-1"), ("a", "tok-1")]


def test_keeper_doesnt_keep_trying_one_that_wont_take_the_token(keeping):
    state, _, refuse = keeping
    refuse.add("b")
    keeper = buildkite.Keeper()
    kept = tended(keeper, ["a", "b"], now=NOW)
    assert kept.signed_in == ("a",)
    assert kept.failed == (("b", "bk wouldn't sign in there. bk isn't installed there."),)
    assert keeper.tend(["a", "b"], now=NOW) is None
    # A new token is worth another go.
    state["login"] = Login("tok-2", "acme", NOW + timedelta(hours=2))
    refuse.clear()
    assert tended(keeper, ["a", "b"], now=NOW + timedelta(hours=1)).signed_in == ("a", "b")


def test_keeper_gives_up_quietly_without_bk_and_says_so_once_without_a_token(keeping, monkeypatch):
    state, signed, _ = keeping
    state["login"] = None
    keeper = buildkite.Keeper()
    assert tended(keeper, ["a"], now=NOW).problem == "bk has no token to give."
    assert keeper.off and keeper.tend(["a"], now=NOW) is None

    monkeypatch.setattr(shutil, "which", lambda name: None)
    without = buildkite.Keeper()
    assert without.tend(["a"], now=NOW) is None and without.off
    assert signed == []


def test_keeper_has_nothing_to_do_with_nothing_running(keeping):
    state, _, _ = keeping
    assert buildkite.Keeper().tend([], now=NOW) is None
    assert state["asked"] == 0


def test_keeper_signs_in_once_with_a_token_that_never_expires(keeping):
    state, signed, _ = keeping
    state["login"] = Login("tok-1", "acme", None)
    keeper = buildkite.Keeper()
    keeper.tend(["a"], now=NOW)
    assert keeper.tend(["a"], now=NOW + timedelta(days=400)) is None
    assert signed == [("a", "tok-1")]
