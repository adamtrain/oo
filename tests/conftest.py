from __future__ import annotations

from typing import Any

import pytest
import textual._wait
import textual.constants

# Textual's pilot sleeps this long, at least twice over, after every key it presses, to see
# whether the app has gone idle. At its usual fiftieth of a second, most of the time the tests
# of oo ui took was spent asleep.
textual._wait.SLEEP_GRANULARITY = 0.002
textual._wait.SLEEP_IDLE = textual._wait.SLEEP_GRANULARITY / 20
# It also waits, after every key, for anything Textual is animating to finish: the line under
# a tab sliding along to the tab just opened takes a third of a second. Nothing here looks at
# one half-way, so they're over at once.
textual.constants.TEXTUAL_ANIMATIONS = "none"


def raw_env(
    id: str,
    branch: str,
    phase: str = "stopped",
    *,
    active: str = "2026-09-30T12:00:00Z",
    created: str = "2026-09-01T00:00:00Z",
    repo: str = "https://github.com/acme/widgets.git",
    commit: str = "a" * 40,
    changed: list[str] | None = None,
    name: str | None = None,
    project: str = "p-1",
    env_class: str = "c-fr",
    desired: str = "running",
    checkout: str = "/workspaces/widgets",
    started: str = "",
) -> dict[str, Any]:
    """Just enough of `ona environment list --format json` to be realistic."""
    git: dict[str, Any] = {"branch": branch, "cloneUrl": repo, "latestCommit": commit}
    if changed:
        git["changedFiles"] = [{"changeType": "CHANGE_TYPE_MODIFIED", "path": p} for p in changed]
        git["totalChangedFiles"] = len(changed)
    metadata = {"name": name, "createdAt": created, "projectId": project}
    if started:
        metadata["lastStartedAt"] = started
    return {
        "id": id,
        "metadata": metadata,
        "spec": {
            "desiredPhase": f"ENVIRONMENT_PHASE_{desired.upper()}",
            "machine": {"class": env_class},
        },
        "status": {
            "phase": f"ENVIRONMENT_PHASE_{phase.upper()}",
            "activitySignal": {"timestamp": active},
            "content": {"git": git, "contentLocationInMachine": checkout},
        },
    }


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch):
    for var in (
        "OO_BRANCH_PREFIX",
        "OO_EDITOR",
        "OO_PROJECT",
        "OO_CLASS",
        "OO_GH_HOSTS",
        "OO_BK_TOKEN",
        "OO_PESTERCHUM",
        "OO_TRUST",
        "OO_OO",
        "OO_ONA_TOKEN",
        "ONA_TOKEN",
        "ONA_ID",
        "TMUX",
        "OO_PROMPTS",
        "OO_CLAUDE_ARGS",
        "OO_TICKET_URL",
        "OO_SUMMARY_MODEL",
    ):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture(autouse=True)
def _own_home(monkeypatch, tmp_path_factory):
    """Give each test a home of its own, with none of this machine's sign-ins in it: oo
    copies the ones it finds into the environments it makes."""
    monkeypatch.setenv("HOME", str(tmp_path_factory.mktemp("home")))


@pytest.fixture(autouse=True)
def _no_queue_seen(monkeypatch):
    """Start each test knowing of no merge queue's site or line, whatever an earlier one
    saw."""
    from oo import zippy

    monkeypatch.setattr(zippy, "KNOWN", {})
    monkeypatch.setattr(zippy, "SEEN", {})


@pytest.fixture(autouse=True)
def ssh_configs(monkeypatch, tmp_path):
    """Keep tests away from the real Claude desktop app's SSH connections."""
    from oo import claude

    path = tmp_path / "ssh_configs.json"
    monkeypatch.setattr(claude, "ssh_configs_path", lambda: path)
    return path
