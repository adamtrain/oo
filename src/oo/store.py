"""What oo keeps on this machine between runs: your settings for `oo ui`, your groups, what
it has run in the background for you, what it stopped when you shut down for the day, and
the Claude Code sessions it last heard running in each environment, and your pet, if you
keep one.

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

from . import attention, pet, prompts, tmux
from .envs import Env, by_branch, clean_group
from .github import MERGE, REBASE
from .stacks import Parted

SETTINGS = "settings.json"
GROUPS = "groups.json"  # where an earlier oo kept your groups
MOVED_GROUPS = "groups.moved.json"  # what that file is called once they're on Ona
IGNORED = "ignored.json"
JUDGED = "judged.json"
MANUAL = "manual.json"
STACKED = "stacked.json"
PARTED = "parted.json"
GISTS = "gists.json"
RAN = "ran.json"
ASLEEP = "asleep.json"
SESSIONS = "sessions.json"
CLEARED = "cleared.json"
PET = "pet.json"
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
    # Where Zippy's site is, for asking it where your pull requests are in the merge queue
    # and how long that is: see `zippy`. Empty, oo goes by the link in the queue's comment
    # under a pull request, which is only there while it's in the queue.
    zippy: str = ""
    # Whether the messages agents send each other show under oo ui's list. m turns it.
    messages: bool = True
    # Whether what agents send each other that's long shows as Claude puts it in a line or
    # two, rather than as it was written. w turns it.
    gists: bool = True
    # Whether the pull requests in a stack that have merged show in oo ui's list. h turns it.
    merged: bool = True
    # Whether oo ui has GitHub take the merged ones out of a stack of yours, leaving the
    # rest stacked: see `stacks`. It changes your stacks unasked, so it's yours to turn on.
    unstack: bool = False
    # Whether oo ui keeps a pet in the corner of its list, that lives on the pull requests
    # you merge.
    pet: bool = False

    @classmethod
    def load(cls) -> Settings:
        kept = _read(SETTINGS)
        named = kept.get("blocking")
        args = kept.get("claude_args")
        most = kept.get("max_updates")
        threads = kept.get("threads")
        tickets = kept.get("ticket_url")
        zippy = kept.get("zippy")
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
            zippy=zippy.strip().rstrip("/") if isinstance(zippy, str) else "",
            messages=kept.get("messages") is not False,
            gists=kept.get("gists") is not False,
            merged=kept.get("merged") is not False,
            unstack=kept.get("unstack") is True,
            pet=kept.get("pet") is True,
        )

    def save(self) -> None:
        kept = {"keep_bk": self.keep_bk, "follow": self.follow}
        checks = {"threads": self.threads, "blocking": list(self.blocking)}
        updates = {"auto_update": self.auto_update, "update_method": self.update_method}
        updates["max_updates"] = self.max_updates
        rest = {"claude_args": self.claude_args, "ticket_url": self.ticket_url}
        rest["messages"] = self.messages
        rest["gists"] = self.gists
        rest["zippy"] = self.zippy
        rest["merged"] = self.merged
        rest["unstack"] = self.unstack
        rest["pet"] = self.pet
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


def load_gists(asked: str) -> dict[str, tuple[str, str]]:
    """The gist Claude gave each message your agents sent each other, by the message's key:
    when it was sent, and its gist. They're all nothing once Claude is `asked` differently."""
    file = _read(GISTS)
    gists = file.get("gists") if file.get("asked") == asked else None
    found = {}
    for message, kept in (gists if isinstance(gists, dict) else {}).items():
        sent, said = (kept.get("sent"), kept.get("gist")) if isinstance(kept, dict) else (0, 0)
        if isinstance(sent, str) and isinstance(said, str):
            found[message] = (sent, said)
    return found


def save_gists(gists: dict[str, tuple[str, str]], asked: str) -> None:
    """Keep the gists, with which instructions Claude was `asked` under."""
    kept = {message: {"sent": sent, "gist": said} for message, (sent, said) in gists.items()}
    _write(GISTS, {"asked": asked, "gists": kept})


def load_manual() -> set[str]:
    """The pull requests you've said to leave out when oo updates branches of its own accord,
    by their addresses."""
    kept = _read(MANUAL).get("pulls")
    return {pull for pull in kept if isinstance(pull, str)} if isinstance(kept, list) else set()


def save_manual(manual: set[str]) -> None:
    _write(MANUAL, {"pulls": sorted(manual)})


def load_cleared() -> datetime | None:
    """When you last cleared the messages agents send each other, if you ever have: every
    one from before then is deleted in each environment as oo reaches it."""
    at = _read(CLEARED).get("at")
    try:
        when = datetime.fromisoformat(at) if isinstance(at, str) else None
    except ValueError:
        return None
    return when if when is None or when.tzinfo else when.replace(tzinfo=UTC)


def save_cleared(at: datetime) -> None:
    _write(CLEARED, {"at": at.isoformat()})


def load_pet() -> pet.Pet | None:
    """Your pet, if you have one."""
    return pet.from_json(_read(PET))


def save_pet(kept: pet.Pet | None) -> None:
    """Keep your pet as it now is. With none, the file goes, if it was there."""
    if kept is None:
        _remove(PET)
    else:
        _write(PET, pet.to_json(kept))


def load_stacked() -> dict[str, str]:
    """What each pull request seen in a stack was stacked on, both by address: what keeps
    one that's merged in its stack after GitHub has had the next merge into main instead."""
    kept = _read(STACKED).get("pulls")
    if not isinstance(kept, dict):
        return {}
    return {upper: lower for upper, lower in kept.items() if isinstance(lower, str)}


def save_stacked(stacked: dict[str, str]) -> None:
    _write(STACKED, {"pulls": dict(sorted(stacked.items()))})


def load_parted() -> list[Parted]:
    """The pull requests oo has taken out of a stack and still has to stack again."""
    found = []
    kept = _read(PARTED).get("stacks")
    for each in kept if isinstance(kept, list) else ():
        try:
            owner, name = each["repo"]
            pulls = tuple(int(n) for n in each["pulls"])
            at = datetime.fromisoformat(each["at"]).astimezone(UTC)
            refused = int(each.get("refused", 0))
            found.append(Parted((str(owner), str(name)), int(each["stack"]), pulls, at, refused))
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
    return found


def save_parted(parted: Parted, over: bool = False) -> None:
    """Keep that some pull requests are to be stacked again, or once it's `over`, forget it.
    The rest are left as they are on disk: another oo's could be among them. With none left
    the file goes."""
    which = (parted.repo, parted.stack)
    kept = [each for each in load_parted() if (each.repo, each.stack) != which]
    kept += [] if over else [parted]
    if kept:
        _write(PARTED, {"stacks": [{**asdict(each), "at": each.at.isoformat()} for each in kept]})
    elif (prompts.folder() / PARTED).exists():
        _remove(PARTED)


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
    """Your groups of environments, as their names on Ona have them.

    An environment's group is the front of its name on Ona, so nothing of it is kept here:
    this is what the list is drawn from, read off the environments each time Ona lists them.
    Whatever changes a name changes the groups, wherever it runs: `oo ui`, `oo group`, or a
    Claude Code session in an environment.

    Two things are only this sitting's. A group that's been seen here stays listed once
    it's empty, to put things in, until it's deleted. And a group just chosen for an
    environment stands until Ona's listing agrees, since renaming it takes Ona a moment.
    """

    names: list[str] = field(default_factory=list)  # every group, in the order they turned up
    of: dict[str, str] = field(default_factory=dict)  # each grouped environment's group, by ID
    pending: dict[str, str] = field(default_factory=dict)  # ones being renamed: ID to group

    def take(self, envs: list[Env]) -> bool:
        """Go by what Ona lists now. Says whether anything changed."""
        was = (list(self.names), dict(self.of))
        for env in envs:
            if env.id in self.pending and self.pending[env.id] == env.group:
                del self.pending[env.id]  # Ona has caught up
        self.of = {}
        for env in envs:
            if group := self.pending.get(env.id, env.group):
                self.of[env.id] = group
        self.names = list(dict.fromkeys([*self.names, *self.of.values()]))
        return was != (self.names, self.of)

    def assign(self, env_id: str, name: str | None) -> None:
        """Put an environment in a group, making the group if it's new, or in none. It
        stands until Ona's listing says the same, or `settled` says it didn't take."""
        name = clean_group(name or "")
        self.pending[env_id] = name
        if name:
            self.of[env_id] = name
            if name not in self.names:
                self.names.append(name)
        else:
            self.of.pop(env_id, None)

    def settled(self, env_id: str) -> None:
        """Ona wouldn't rename an environment, so its group is whatever Ona lists."""
        self.pending.pop(env_id, None)

    def rename(self, old: str, new: str) -> bool:
        """Call a group something else. False if that's nothing, or another group's name."""
        new = clean_group(new)
        if old not in self.names or not new or (new != old and new in self.names):
            return False
        self.names[self.names.index(old)] = new
        for env_id, group in list(self.of.items()):
            if group == old:
                self.of[env_id] = self.pending[env_id] = new
        return True

    def remove(self, name: str) -> None:
        """Forget a group. What was in it is in no group."""
        self.names = [each for each in self.names if each != name]
        for env_id, group in list(self.of.items()):
            if group == name:
                del self.of[env_id]
                self.pending[env_id] = ""

    def forget(self, env_id: str) -> None:
        """An environment is gone for good."""
        self.of.pop(env_id, None)
        self.pending.pop(env_id, None)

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


def old_groups() -> dict[str, str]:
    """The groups an earlier oo kept on this machine, as each environment's group by its
    ID. They're in the environments' names on Ona now, and this is what's left to move."""
    found: dict[str, str] = {}
    for group in _read(GROUPS).get("groups") or []:
        name = group.get("name") if isinstance(group, dict) else None
        if isinstance(name, str) and clean_group(name):
            for env_id in group.get("environments") or []:
                if isinstance(env_id, str):
                    found.setdefault(env_id, clean_group(name))
    return found


def moved_groups() -> None:
    """The groups an earlier oo kept here have all been moved, so its file is put aside."""
    folder = prompts.folder()
    with contextlib.suppress(OSError):
        (folder / GROUPS).replace(folder / MOVED_GROUPS)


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
