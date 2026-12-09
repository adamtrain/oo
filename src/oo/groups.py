"""Moving the groups an earlier oo kept on this machine into the environments' names on Ona.

Groups used to be a file here, which nothing but the oo on this machine could read. An
environment's group is now the front of its name on Ona, where every oo of yours reads it,
a Claude Code session's in an environment included. The first oo to run with the old file
still here renames each environment the file had in a group, and puts the file aside.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from . import ona, store
from .envs import MAX_TITLE, Env, join_title, split_title
from .ona import OnaError


def fitted(group: str, name: str) -> str:
    """An environment's name on Ona for `group` and `name`, with the name cut short if the
    two together are more than Ona takes."""
    title = join_title(group, name)
    if len(title) <= MAX_TITLE:
        return title
    return join_title(group, name[: max(len(name) - (len(title) - MAX_TITLE), 0)])[:MAX_TITLE]


def to_move(envs: list[Env]) -> dict[str, str]:
    """The name Ona is to give each environment an earlier oo had in a group, by its ID.
    One that has a group on Ona already keeps it."""
    old = store.old_groups()
    return {
        env.id: fitted(old[env.id], env.name) for env in envs if env.id in old and not env.group
    }


def move(
    envs: list[Env], rename: Callable[[str, str], None] = ona.rename
) -> tuple[list[Env], int, list[str]]:
    """Move the groups an earlier oo kept here into the names of `envs` on Ona.

    Returns the environments as they are now, how many were renamed, and what went wrong
    with any that weren't. The old file is put aside once nothing is left to move, so one
    Ona wouldn't rename is tried again next time.
    """
    if not store.old_groups():
        return envs, 0, []
    moving = to_move(envs)

    def one(env_id: str) -> str:
        try:
            rename(env_id, moving[env_id])
        except OnaError as e:
            return str(e)
        return ""

    with ThreadPoolExecutor(max_workers=8) as pool:
        problems = dict(zip(moving, pool.map(one, moving), strict=True))
    moved = {env_id for env_id, problem in problems.items() if not problem}
    if len(moved) == len(moving):
        store.moved_groups()
    now = []
    for env in envs:
        if env.id in moved:
            group, name = split_title(moving[env.id])
            env = dataclasses.replace(env, group=group, name=name)
        now.append(env)
    return now, len(moved), [problem for problem in problems.values() if problem]
