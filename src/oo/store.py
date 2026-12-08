"""What oo keeps on this machine between runs: your settings for `oo ui`, your groups, what
it has run in the background for you, what it stopped when you shut down for the day, and
the Claude Code sessions it last heard running in each environment.

They live as JSON files in the same folder as your library, which reads only .md and .txt
files, so they stay out of its way.
"""

from __future__ import annotations

import contextlib
import json
import re
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any

from . import attention, prompts, tmux
from .envs import Env, by_branch
from .github import MERGE, REBASE

SETTINGS = "settings.json"
GROUPS = "groups.json"
IGNORED = "ignored.json"
JUDGED = "judged.json"
MANUAL = "manual.json"
RAN = "ran.json"
ASLEEP = "asleep.json"
SESSIONS = "sessions.json"
# The folder, beside them, that evidence copied from environments goes in.
EVIDENCE = "evidence"


def _read(name: str) -> dict[str, Any]:
    """What a file in oo's folder holds. One that's missing or mangled holds nothing."""
    try:
        data = json.loads((prompts.folder() / name).read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(name: str, data: dict[str, Any]) -> None:
    """Replace a file in oo's folder, all at once, making the folder if it isn't there."""
    folder = prompts.folder()
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=folder, prefix=f".{name}.", delete=False) as f:
        temp = Path(f.name)
        try:
            json.dump(data, f, indent=2)
            f.write("\n")
        except BaseException:
            f.close()
            temp.unlink(missing_ok=True)
            raise
    temp.replace(folder / name)


def _stamp(name: str) -> int:
    """When a file in oo's folder was last written, to tell whether it has been since. A
    file that isn't there has never been."""
    try:
        return (prompts.folder() / name).stat().st_mtime_ns
    except OSError:
        return 0


def _remove(name: str) -> None:
    """Take a file out of oo's folder. One that isn't there is none the worse."""
    # One that can't be removed is rewritten or removed the next time there's cause to.
    with contextlib.suppress(OSError):
        (prompts.folder() / name).unlink(missing_ok=True)


# The checks counted as holding a merge up, besides the ones GitHub says are required.
BLOCKING = ("branch-freshness",)
# How many times running oo updates a pull request's branch of its own accord, with its
# checks failing again after each, before it leaves the pull request to you. Yours to change.
UPDATES = 5


@dataclass(slots=True)
class Settings:
    """What you've chosen in `oo ui`'s settings."""

    # Whether oo ui keeps bk signed in on every running environment. It copies a credential
    # into them, so it's yours to turn on.
    keep_bk: bool = False
    # Whether starting something from the library takes you to it, rather than leaving you
    # where you were while it gets going.
    follow: bool = True
    # What a pull request's unresolved review threads are to you: only counted, flagged for
    # the comments in them that are new to you, or holding it up. GitHub merges with threads
    # open, so they hold nothing up unless you say they do.
    threads: str = attention.NEW
    # Checks that hold a merge up without GitHub calling them required, by name. They count
    # along with the required ones, and no others do.
    blocking: tuple[str, ...] = BLOCKING
    # Arguments every Claude Code that oo ui runs in an environment is given, as you'd type
    # them, after any in $OO_CLAUDE_ARGS. What comes from the library can add its own.
    claude_args: str = ""
    # Whether oo ui updates the branch of a pull request of yours whose checks have failed,
    # as GitHub's Update branch button does, to have them run again. It pushes to your
    # branches without asking each time, so it's yours to turn on.
    auto_update: bool = False
    # How a branch is updated, by oo ui of its own accord or when you ask it to: by merging
    # its base in, or by rebasing onto it. GitHub has no setting of a repository's to go by.
    update_method: str = MERGE
    # How many of those updates running oo ui makes to one pull request, with its checks
    # failing again after each, before it leaves it to you. None is no limit at all.
    max_updates: int = UPDATES
    # Where your tickets live on the web, with {} where a ticket's name goes, for opening
    # the one a branch is named for. Empty, $OO_TICKET_URL says where, if it's set.
    ticket_url: str = ""

    @classmethod
    def load(cls) -> Settings:
        kept = _read(SETTINGS)
        named = kept.get("blocking")
        args = kept.get("claude_args")
        most = kept.get("max_updates")
        threads = kept.get("threads")
        tickets = kept.get("ticket_url")
        if threads not in attention.THREADS:
            # What was kept before there were three to choose from: whether they hold it up.
            threads = attention.BLOCK if kept.get("threads_block") is True else attention.NEW
        return cls(
            keep_bk=kept.get("keep_bk") is True,
            follow=kept.get("follow") is not False,
            threads=threads,
            blocking=tuple(name for name in named if isinstance(name, str) and name.strip())
            if isinstance(named, list)
            else BLOCKING,
            claude_args=args.strip() if isinstance(args, str) else "",
            auto_update=kept.get("auto_update") is True,
            update_method=REBASE if kept.get("update_method") == REBASE else MERGE,
            # True is a whole number to Python, and isn't one here.
            max_updates=most if type(most) is int and most >= 0 else UPDATES,
            ticket_url=tickets.strip() if isinstance(tickets, str) else "",
        )

    def save(self) -> None:
        kept = {"keep_bk": self.keep_bk, "follow": self.follow}
        checks = {"threads": self.threads, "blocking": list(self.blocking)}
        updates = {"auto_update": self.auto_update, "update_method": self.update_method}
        updates["max_updates"] = self.max_updates
        rest = {"claude_args": self.claude_args, "ticket_url": self.ticket_url}
        _write(SETTINGS, {**kept, **checks, **rest, **updates})

    @property
    def threads_block(self) -> bool:
        """Whether a pull request with unresolved review threads counts as held up by them."""
        return self.threads == attention.BLOCK

    @property
    def args(self) -> tuple[str, ...]:
        """Those arguments, one by one. Ones that can't be made sense of are none at all."""
        try:
            return prompts.arguments(self.claude_args)
        except prompts.Unusable:
            return ()


# What a write that was cut short leaves in oo's folder, and among the prompts in it.
LEFTOVER = re.compile(r"\.[A-Za-z0-9_]{8}\.tmp|\..+\.json\.[A-Za-z0-9_]{8}")


def tidy(older: timedelta = timedelta(hours=1)) -> int:
    """Clear away what writes that were cut short left behind in oo's folder: the hidden
    files each was writing to before putting it in place. Says how many there were.

    Only ones `older` than any write still going could be.
    """
    cleared = 0
    before = (datetime.now(UTC) - older).timestamp()
    try:
        for path in prompts.folder().rglob(".*"):
            if LEFTOVER.fullmatch(path.name) and path.is_file() and path.stat().st_mtime < before:
                path.unlink()
                cleared += 1
    except OSError:
        pass  # it'll still be there next time
    return cleared


def load_ignored() -> dict[str, int]:
    """The review threads you've said to ignore: how many comments each had then, by its ID.

    One with more in it since is no longer ignored.
    """
    return {
        thread: count
        for thread, count in _read(IGNORED).items()
        if isinstance(count, int) and not isinstance(count, bool)
    }


def save_ignored(ignored: dict[str, int]) -> None:
    _write(IGNORED, dict(ignored))


def load_judged(asked: str) -> dict[str, tuple[str, bool]]:
    """What's been made of the comments programs left on your pull requests, by each one's
    ID: when it was written as it was judged, and whether it wants anything of you.

    One rewritten since wants judging again. So do all of them once Claude is `asked`
    differently from when they were judged, so what was kept under other instructions is
    nothing.
    """
    found = {}
    file = _read(JUDGED)
    comments = file.get("comments") if file.get("asked") == asked else None
    for comment, kept in (comments if isinstance(comments, dict) else {}).items():
        written, wants = (
            (kept.get("written"), kept.get("wants")) if isinstance(kept, dict) else (0, 0)
        )
        if isinstance(written, str) and isinstance(wants, bool):
            found[comment] = (written, wants)
    return found


def save_judged(judged: dict[str, tuple[str, bool]], asked: str) -> None:
    """Keep what's been made of them, with which instructions Claude was `asked` under."""
    kept = {comment: {"written": at, "wants": wants} for comment, (at, wants) in judged.items()}
    _write(JUDGED, {"asked": asked, "comments": kept})


def load_manual() -> set[str]:
    """The pull requests you've said to leave out when oo updates branches of its own accord,
    by their addresses."""
    kept = _read(MANUAL).get("pulls")
    return {pull for pull in kept if isinstance(pull, str)} if isinstance(kept, list) else set()


def save_manual(manual: set[str]) -> None:
    _write(MANUAL, {"pulls": sorted(manual)})


# How something run in the background stands: still at it, finished, ended badly, or cut
# short by oo closing, which is what ends an agent of oo's own.
WORKING, DONE, FAILED, CUT = "working", "done", "failed", "cut short"
# How many of them are remembered, and the most of what one came to that's kept.
REMEMBERED, LONGEST = 50, 100_000


@dataclass(slots=True, eq=False)
class Ran:
    """Something oo ran in the background: what, on which environment, and what came of it."""

    title: str
    env: str  # what the environment was called then
    env_id: str
    started: str  # when, as ISO 8601
    agents: int = 1
    state: str = WORKING
    ended: str = ""
    result: str = ""  # what it said at the end, or what each of a swarm's agents said
    # The folder in the environment its {{evidence}} blank was filled in with, and where oo
    # copied that folder to on this machine once it was done, if there was anything in it.
    evidence: str = ""
    kept: str = ""
    # Where it is while the oo that ran it is open: a tab in the environment's details.
    tab: str = ""

    @property
    def when(self) -> datetime | None:
        """When it ended, or else when it started."""
        try:
            return datetime.fromisoformat(self.ended or self.started)
        except ValueError:
            return None

    def end(self, ok: bool, result: str) -> None:
        self.state = DONE if ok else FAILED
        self.ended = datetime.now(UTC).isoformat(timespec="seconds")
        self.result = result


def began(title: str, env: Env, agents: int = 1, evidence: str = "") -> Ran:
    """A record of something that's starting now on `env`."""
    name = env.name or env.branch or env.id
    started = datetime.now(UTC).isoformat(timespec="seconds")
    return Ran(
        title=title, env=name, env_id=env.id, started=started, agents=agents, evidence=evidence
    )


def evidence_home() -> Path:
    """Where the evidence oo copies from environments is kept, beside your library."""
    return prompts.folder() / EVIDENCE


def evidence_for(ran: Ran) -> Path:
    """Where on this machine to keep what `ran` left in its evidence folder."""
    stamp = re.sub(r"[^0-9]", "", ran.started)[:14]
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", ran.env).strip("-") or "env"
    return evidence_home() / f"{stamp}-{name}-{PurePosixPath(ran.evidence).name}"


def load_ran() -> list[Ran]:
    """What's been run in the background, oldest first. What was still going was cut short."""
    found = []
    for kept in _read(RAN).get("ran") or []:
        if not isinstance(kept, dict):
            continue
        text = {key: kept.get(key) for key in ("title", "env", "env_id", "started", "state")}
        if not all(isinstance(value, str) and value for value in text.values()):
            continue
        agents, ended, result = kept.get("agents"), kept.get("ended"), kept.get("result")
        evidence, copied = kept.get("evidence"), kept.get("kept")
        found.append(
            Ran(
                **text,
                agents=agents if isinstance(agents, int) and agents > 0 else 1,
                ended=ended if isinstance(ended, str) else "",
                result=result if isinstance(result, str) else "",
                evidence=evidence if isinstance(evidence, str) else "",
                kept=copied if isinstance(copied, str) else "",
            )
        )
        if found[-1].state == WORKING:
            found[-1].state = CUT
    return found


def save_ran(ran: list[Ran]) -> None:
    """Keep the latest of what's been run, without where each is on the screen."""
    kept = []
    for each in ran[-REMEMBERED:]:
        said = asdict(each) | {"result": each.result[:LONGEST]}
        del said["tab"]
        kept.append(said)
    _write(RAN, {"ran": kept})


@dataclass(slots=True)
class Groups:
    """Your own way of grouping environments, which Ona knows nothing about.

    An environment is in one group at most, and is remembered by its ID, so that it stays
    put when its branch changes.
    """

    names: list[str] = field(default_factory=list)  # every group, in the order they were made
    of: dict[str, str] = field(default_factory=dict)  # each grouped environment's group, by ID
    # When the file was last written, as it stood when these were read from it or kept in
    # it. Something else can write it meanwhile: `oo new --group` does, with `oo ui` open.
    stamp: int = field(default=0, compare=False)

    @classmethod
    def load(cls) -> Groups:
        groups = cls(stamp=_stamp(GROUPS))
        for group in _read(GROUPS).get("groups") or []:
            name = group.get("name") if isinstance(group, dict) else None
            if isinstance(name, str) and name.strip() and name.strip() not in groups.names:
                groups.names.append(name.strip())
                for env_id in group.get("environments") or []:
                    if isinstance(env_id, str):
                        groups.of.setdefault(env_id, name.strip())
        return groups

    def save(self) -> None:
        listed = [
            {"name": name, "environments": sorted(i for i, g in self.of.items() if g == name)}
            for name in self.names
        ]
        _write(GROUPS, {"groups": listed})
        self.stamp = _stamp(GROUPS)

    def refresh(self) -> bool:
        """Read them again if something else has written the file since. Says whether it had.

        Every change starts with this, so that it's made to the groups as they are now, and
        keeping it doesn't undo what the other wrote.
        """
        if _stamp(GROUPS) == self.stamp:
            return False
        fresh = Groups.load()
        self.names, self.of, self.stamp = fresh.names, fresh.of, fresh.stamp
        return True

    def assign(self, env_id: str, name: str | None) -> None:
        """Put an environment in a group, making the group if it's new, or in none."""
        self.refresh()
        name = (name or "").strip()
        if not name:
            self.of.pop(env_id, None)
            return
        if name not in self.names:
            self.names.append(name)
        self.of[env_id] = name

    def rename(self, old: str, new: str) -> bool:
        """Call a group something else. False if that's nothing, or another group's name."""
        self.refresh()
        new = new.strip()
        if old not in self.names or not new or (new != old and new in self.names):
            return False
        self.names[self.names.index(old)] = new
        self.of = {env_id: new if group == old else group for env_id, group in self.of.items()}
        return True

    def remove(self, name: str) -> None:
        """Forget a group. What was in it is in no group."""
        self.refresh()
        if name in self.names:
            self.names.remove(name)
        self.of = {env_id: group for env_id, group in self.of.items() if group != name}

    def forget(self, env_id: str) -> None:
        """An environment is gone for good."""
        self.refresh()
        self.of.pop(env_id, None)

    def sections(self, envs: list[Env]) -> list[tuple[str | None, list[Env]]]:
        """The list in sections: each group A to Z with what's in it, then what's in none.

        With no groups there's one section, with no name. Each is in order of branch.
        """
        if not self.names:
            return [(None, by_branch(envs))]
        ordered = sorted(self.names, key=str.lower)
        found: list[tuple[str | None, list[Env]]] = [
            (name, by_branch([e for e in envs if self.of.get(e.id) == name])) for name in ordered
        ]
        rest = by_branch([e for e in envs if self.of.get(e.id) not in self.names])
        return [*found, (None, rest)] if rest else found


@dataclass(slots=True)
class Slept:
    """An environment that shutting down stopped, and the Claude Code sessions it ended there.

    Each session is as it was at the last: what it's called, which conversation was in it,
    what its Claude Code was started with, and what it was doing.
    """

    id: str
    name: str  # what the environment was called then
    sessions: list[tmux.Kept] = field(default_factory=list)


@dataclass(slots=True)
class Asleep:
    """oo shut down for the day: when, and what there is to bring back when it starts up."""

    at: str  # when, as ISO 8601
    envs: list[Slept] = field(default_factory=list)

    @property
    def when(self) -> datetime:
        """When it shut down. One whose time can't be read shut down just now."""
        try:
            return datetime.fromisoformat(self.at)
        except ValueError:
            return datetime.now(UTC)

    @property
    def sessions(self) -> int:
        """How many sessions there are to bring back, over all of them."""
        return sum(len(env.sessions) for env in self.envs)


def _session(said: Any) -> tmux.Kept | None:
    """A session as a file has it. One with no name is none."""
    name = said.get("name") if isinstance(said, dict) else None
    if not isinstance(name, str) or not name:
        return None
    text = {key: said.get(key) for key in ("label", "state", "session")}
    label, state, session = (v if isinstance(v, str) else "" for v in text.values())
    args = said.get("args")
    good = isinstance(args, list) and all(isinstance(arg, str) for arg in args)
    state = state if state in tmux.STATES else ""
    return tmux.Kept(name, label or name, None, state, session, tuple(args) if good else ())


def _said(kept: tmux.Kept) -> dict[str, Any]:
    """A session as a file keeps it: all that it takes to start it again as it was."""
    return {
        "name": kept.name,
        "label": kept.label,
        "state": kept.state,
        "session": kept.session,
        "args": list(kept.args),
    }


def asleep(envs: list[Slept]) -> Asleep:
    """A record of shutting down now, with `envs` to bring back."""
    return Asleep(at=datetime.now(UTC).isoformat(timespec="seconds"), envs=envs)


def load_asleep() -> Asleep | None:
    """What oo stopped when it shut down, if it's shut down now. None if it isn't."""
    kept = _read(ASLEEP)
    at = kept.get("at")
    if not isinstance(at, str) or not at:
        return None
    found = []
    for env in kept.get("environments") or []:
        if not isinstance(env, dict) or not isinstance(env.get("id"), str) or not env["id"]:
            continue
        sessions = [kept for said in env.get("sessions") or [] if (kept := _session(said))]
        name = env.get("name")
        found.append(
            Slept(env["id"], name if isinstance(name, str) and name else env["id"], sessions)
        )
    return Asleep(at=at, envs=found)


def save_asleep(asleep: Asleep | None) -> None:
    """Keep what shutting down stopped, or with None, forget it: oo has started up again."""
    if asleep is None:
        _remove(ASLEEP)
        return
    listed = [
        {"id": env.id, "name": env.name, "sessions": [_said(kept) for kept in env.sessions]}
        for env in asleep.envs
    ]
    _write(ASLEEP, {"at": asleep.at, "environments": listed})


@dataclass(slots=True)
class Left:
    """The Claude Code sessions oo last heard running in an environment, each as it was then,
    and when Ona had last started the environment, as Ona says it.

    Stopping an environment ends its sessions. One that Ona says it has started since has
    lost the ones here that it isn't running, and they're there to be started again.
    """

    started: str
    sessions: list[tmux.Kept] = field(default_factory=list)


def load_left() -> dict[str, Left]:
    """The sessions last heard running in each environment that had any, by its ID."""
    found = {}
    for env_id, kept in _read(SESSIONS).items():
        if not isinstance(kept, dict):
            continue
        started, listed = kept.get("started"), kept.get("sessions")
        listed = listed if isinstance(listed, list) else []
        sessions = [session for said in listed if (session := _session(said))]
        if sessions:
            found[env_id] = Left(started if isinstance(started, str) else "", sessions)
    return found


def save_left(left: dict[str, Left]) -> None:
    """Keep them. An environment with none left isn't kept, and nor is the file with no
    environments."""
    kept = {
        env_id: {"started": each.started, "sessions": [_said(kept) for kept in each.sessions]}
        for env_id, each in left.items()
        if each.sessions
    }
    if kept:
        _write(SESSIONS, kept)
    else:
        _remove(SESSIONS)
