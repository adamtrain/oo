"""Your Buildkite CLI token: asked for through bk here, and handed to bk in an environment."""

from __future__ import annotations

import json
import shlex
import shutil
import subprocess
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from . import ssh


class BuildkiteError(Exception):
    def __init__(self, message: str, hint: str | None = None):
        super().__init__(message)
        self.hint = hint


@dataclass(frozen=True, slots=True)
class Login:
    """The access token bk is signed in with, and the organization it's for."""

    token: str = field(repr=False)  # kept out of anything that prints a Login
    org: str
    expires: datetime | None = None  # None if Buildkite didn't say

    def expiry(self, now: datetime | None = None) -> str:
        """e.g. `expires in 7h`, or nothing if Buildkite didn't say when."""
        if self.expires is None:
            return ""
        minutes = int((self.expires - (now or datetime.now(UTC))).total_seconds() // 60)
        if minutes < 0:
            return "already expired"
        if minutes < 60:
            return f"expires in {max(minutes, 1)}m"
        hours = minutes // 60
        return f"expires in {hours}h" if hours < 48 else f"expires in {hours // 24}d"


def _when(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def _ask(bk: str, *args: str, timeout: float) -> subprocess.CompletedProcess[str]:
    """What bk says to `args`. Raises BuildkiteError if it takes too long to."""
    try:
        return subprocess.run(
            [bk, *args],
            # It can be asked in the background, while something else has the terminal.
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise BuildkiteError("bk took too long to answer.") from None


def _no_token(done: subprocess.CompletedProcess[str]) -> BuildkiteError:
    said = done.stderr.strip().splitlines()
    return BuildkiteError("bk has no token to give.", hint=said[-1] if said else None)


def _read(printed: str) -> dict[str, object]:
    try:
        data = json.loads(printed)
    except json.JSONDecodeError:
        data = None
    return data if isinstance(data, dict) else {}


def _older(bk: str, timeout: float) -> dict[str, object]:
    """What `bk auth token --json` would say, from a bk that hasn't got it."""
    token = _ask(bk, "auth", "token", timeout=timeout)
    if token.returncode:
        raise _no_token(token)
    status = _ask(bk, "auth", "status", timeout=timeout)
    if status.returncode:
        raise _no_token(status)
    said = _read(status.stdout)
    about = said.get("token")
    return {
        "access_token": token.stdout,
        "organization_slug": said.get("organization_slug"),
        "expires_at": about.get("expires_at") if isinstance(about, dict) else None,
    }


def login(timeout: float = 60) -> Login:
    """The token bk is signed in with on this machine, renewed by bk first if it had expired.

    bk keeps it in your system's keychain, so there's no file to read: `bk auth token --json`
    hands it over, along with its organization and when it expires. Only what bk prints to
    stderr ever goes into an error, since its stdout is the token.

    A bk from before it took --json, as an environment's can be, is asked twice: for the
    token alone, and for what it's signed in as, which says the rest.
    """
    bk = shutil.which("bk")
    if not bk:
        raise BuildkiteError(
            "bk isn't installed.",
            hint="Install the Buildkite CLI, then run [bold]bk auth login[/].",
        )
    done = _ask(bk, "auth", "token", "--json", timeout=timeout)
    if not done.returncode:
        data = _read(done.stdout)
    elif "unknown flag" in done.stderr:
        data = _older(bk, timeout)
    else:
        raise _no_token(done)
    token, org = data.get("access_token"), data.get("organization_slug")
    if not (isinstance(token, str) and token.strip() and isinstance(org, str) and org.strip()):
        raise BuildkiteError(
            "bk didn't say which token and organization it's signed in with.",
            hint="Check [bold]bk auth status[/], and that bk is up to date.",
        )
    return Login(token=token.strip(), org=org.strip(), expires=_when(data.get("expires_at")))


def sign_in_command(org: str) -> str:
    """The shell that signs bk in for `org` in an environment, with the token from its stdin.

    bk only takes a token as an argument, so it's on bk's own command line there for the moment
    bk runs, but never on ssh's here. bk exits happily when it has nowhere to keep a token, so
    asking for the token back is what tells us it stuck.
    """
    o = shlex.quote(org)
    script = (
        'command -v bk >/dev/null || { echo "bk isn\'t installed there." >&2; exit 127; }; '
        "IFS= read -r token || exit 1; "
        f'bk auth login --org {o} --token "$token" >/dev/null || exit 1; '
        f"bk auth token --org {o} >/dev/null 2>&1 || "
        '{ echo "bk there had nowhere to keep the token." >&2; exit 1; }'
    )
    # Whatever your shell is in the environment, sh reads this the same way.
    return f"sh -c {shlex.quote(script)}"


def sign_in(env_id: str, login: Login) -> None:
    """Sign bk in on the environment as it is here. Raises ssh.SshError if that doesn't work.

    Only the access token goes. The refresh token that renews it stays here: Buildkite replaces
    it on each use, so sharing it would sign out whichever machine renewed second.
    """
    try:
        ssh.feed(
            env_id,
            sign_in_command(login.org),
            login.token.encode() + b"\n",
            failed="bk wouldn't sign in there.",
        )
    except ssh.SshError as e:
        # bk has no reason to repeat the token back, but it mustn't reach your terminal if it does.
        hint = (e.hint or "").replace(login.token, "<token>") or None
        raise ssh.SshError(str(e), hint=hint) from None


# How long to leave bk alone after it hands back a token that has already expired.
RETRY_AFTER = timedelta(seconds=30)


@dataclass(frozen=True, slots=True)
class Kept:
    """What one round of `Keeper.tend` did."""

    login: Login | None = None
    signed_in: tuple[str, ...] = ()  # the environments that got the token, by ID
    failed: tuple[tuple[str, str], ...] = ()  # the ones that didn't, each with why
    renewed: bool = False  # whether it's a newer token than the one before
    problem: str = ""  # why there's no token to give, the first time that's so


class Keeper:
    """Keeps bk signed in on every running environment, for as long as you keep calling `tend`.

    It hands each one the token bk has on this machine, and again whenever that token has
    expired and bk here has renewed it. bk in an environment forgets its token when the
    environment stops, so one that comes back gets it again too.
    """

    def __init__(self) -> None:
        self.off = False  # set once it's clear there's no token to keep
        self._login: Login | None = None
        self._given: dict[str, str] = {}  # the token each running environment last got
        self._refused: dict[str, str] = {}  # the token each one last wouldn't take
        self._wait_until: datetime | None = None

    def tend(
        self,
        running: Iterable[str],
        prepare: Callable[[str], None] | None = None,
        now: datetime | None = None,
    ) -> Kept | None:
        """Sign bk in wherever it's due among the `running` environments, given by ID.

        `prepare` gets each one ready to reach over ssh first. Returns what it did, or None if
        there was nothing to do.
        """
        now = now or datetime.now(UTC)
        running = list(running)
        if self.off or not running:
            return None
        if self._wait_until and now < self._wait_until:
            return None
        before = current = self._login
        if current is None or (current.expires is not None and now >= current.expires):
            try:
                current = login()
            except BuildkiteError as e:
                if before is None:
                    # Nothing to keep. Say so the once, unless bk just isn't something you use.
                    self.off = True
                    return Kept(problem=str(e)) if shutil.which("bk") else None
                self._wait_until = now + RETRY_AFTER
                return None
            if current.expires is not None and now >= current.expires:
                # bk gave back the one that's run out. Give it a moment to get a new one.
                self._wait_until = now + RETRY_AFTER
                return None
            self._login = current
        self._given = {i: t for i, t in self._given.items() if i in running}
        self._refused = {i: t for i, t in self._refused.items() if i in running}
        signed_in, failed = [], []
        for env_id in running:
            if current.token in (self._given.get(env_id), self._refused.get(env_id)):
                continue
            try:
                if prepare:
                    prepare(env_id)
                sign_in(env_id, current)
            except ssh.SshError as e:
                self._refused[env_id] = current.token
                failed.append((env_id, " ".join(part for part in (str(e), e.hint) if part)))
            else:
                self._given[env_id] = current.token
                signed_in.append(env_id)
        if not signed_in and not failed:
            return None
        return Kept(
            login=current,
            signed_in=tuple(signed_in),
            failed=tuple(failed),
            renewed=before is not None and before.token != current.token,
        )
