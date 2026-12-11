from __future__ import annotations

import json
from dataclasses import replace

import pytest
from conftest import raw_env

from oo import ssh, zippy
from oo.envs import Env
from oo.github import BranchStatus, PullRequest
from oo.zippy import Line

SITE = "https://zippy.example.com"
REPO = ("acme", "widgets")
URL = "https://github.com/acme/widgets/pull/"


def said(*numbers: int, owner: str = "acme", repo: str = "widgets") -> str:
    """What the site sends back for a queue with those pull requests in it, in that order."""
    entries = [
        {"position": at, "pr": {"number": number, "url": f"{URL}{number}"}, "status": "queued"}
        for at, number in enumerate(numbers, 1)
    ]
    queue = {"owner": owner, "repo": repo, "branch": "main"}
    return json.dumps({"queue": queue, "entries": entries, "waiting": [{"pr": {"number": 99}}]})


def boxed(number: int, stage: str = "queued", **more) -> PullRequest:
    """A pull request with the queue's box under it. In the queue, its comment links to
    the queue's site."""
    site = SITE if stage == "queued" else ""
    said = {"box": "IC_1", "ticked": True, "stage": stage, "site": site, **more}
    return PullRequest(number, "approved", f"{URL}{number}", **said)


@pytest.fixture
def asked(monkeypatch):
    """Zippy's site, answering: what was asked from which environment, and what it says
    back, which is yours to change. None for an environment that can't ask."""
    calls: list[tuple[str, str]] = []
    answers: dict[str, str | None] = {}

    def capture(env_id, command, *, failed, timeout=60, data=None):
        calls.append((env_id, command))
        answer = answers.get(env_id, answers.get(""))
        if answer is None:
            raise ssh.SshError(failed)
        return answer

    monkeypatch.setattr(ssh, "capture", capture)
    return calls, answers


def test_the_line_is_each_pull_requests_place_and_how_many_there_are():
    line = zippy.parse(said(41, 7, 12), REPO)
    assert line == Line({41: 1, 7: 2, 12: 3}, {99: ()}) and line.long == 3
    assert zippy.parse(said(), REPO) == Line({}, {99: ()})  # nobody in it
    # Whatever the repository is called there, in whatever case.
    assert zippy.parse(said(7, owner="Acme", repo="Widgets"), REPO).places == {7: 1}
    # Without a place given, it's where it comes.
    queue = {"owner": "acme", "repo": "widgets"}
    loose = json.dumps({"queue": queue, "entries": [{"pr": {"number": 7}}]})
    assert zippy.parse(loose, REPO) == Line({7: 1})


def test_who_waits_to_go_in_has_no_place_but_what_holds_it_back():
    queue = {"owner": "acme", "repo": "widgets"}
    reasons = [
        {"code": "not_approved", "text": "needs an approving review"},
        {"code": "pr_checks_pending", "text": "required PR checks are pending"},
        {"code": "brand_new_thing", "text": "something Zippy says now"},
    ]
    waiting = [
        {"pr": {"number": 8}, "reasons": reasons},
        {"pr": {"number": 9}},  # held back by nothing that's said
        {"pr": {"number": 7}, "reasons": []},  # already in the line, where that counts
        {"pr": "odd", "reasons": "odd"},
    ]
    entries = [{"position": 1, "pr": {"number": 7}}]
    line = zippy.parse(json.dumps({"queue": queue, "entries": entries, "waiting": waiting}), REPO)
    held = ("needs approval", "waiting on checks", "brand new thing")
    assert line == Line({7: 1}, {8: held, 9: ()})
    assert line.long == 1  # only those in the line


def test_what_isnt_this_repositorys_line_is_nothing():
    assert zippy.parse(said(7, repo="gadgets"), REPO) is None
    assert zippy.parse(json.dumps({"entries": [{"pr": {"number": 7}}]}), REPO) is None
    for odd in ("", "Protected by Vercel", "[]", '{"entries": 3}', '{"error": "no"}'):
        assert zippy.parse(odd, REPO) is None


def test_asking_is_from_inside_an_environment_as_that_environment(asked):
    calls, answers = asked
    answers[""] = said(41, 7)
    assert zippy.ask("e1", REPO, SITE) == Line({41: 1, 7: 2}, {99: ()})
    [(env_id, command)] = calls
    assert env_id == "e1"
    # Who it is comes from Ona, made out to the site, and goes down a pipe to curl.
    assert command.startswith(f"ona idp token --audience {SITE} | ")
    assert command.endswith(f"curl -fsS -m 10 -H @- {SITE}/api/queue")
    answers[""] = None
    assert zippy.ask("e1", REPO, SITE) is None  # the environment can't be reached, or won't say
    # Only the plain address of a site is asked: it goes in a command, and is told who you are.
    answers[""] = said(41, 7)
    for odd in ("", "http://zippy.example.com", f"{SITE}/api", f"{SITE}; rm -rf ~", "$(whoami)"):
        assert zippy.ask("e1", REPO, odd) is None
    assert len(calls) == 2


def test_nothing_is_asked_until_the_queues_comment_has_said_where_its_site_is(asked):
    calls, answers = asked
    answers[""] = said(7)
    env = Env.from_json(raw_env("e1", "sam/in", "running"))
    unqueued = boxed(7, stage="not queued")
    statuses = {"e1": BranchStatus(pr=unqueued)}
    assert not zippy.wanted([env], statuses)
    assert zippy.placed([env], statuses) == statuses and calls == []
    # In the queue, its comment links to its page on the site, which is where to ask.
    queued = {"e1": BranchStatus(pr=boxed(7))}
    assert zippy.wanted([env], queued)
    assert zippy.placed([env], queued)["e1"].pr.place == 1
    # And that's remembered once it's out again, for how long the line is.
    answers[""] = said(41)
    assert zippy.wanted([env], statuses)
    assert zippy.placed([env], statuses)["e1"] == BranchStatus(
        pr=replace(unqueued, queue=1), queue=1
    )
    assert [command.rsplit(" ", 1)[1] for _, command in calls] == [f"{SITE}/api/queue"] * 2
    # Never for a pull request without a merge queue's box: GitHub's own queue says it all.
    plain = PullRequest(7, "approved", f"{URL}7", queued=3, queue=22, site=SITE)
    assert not zippy.wanted([env], {"e1": BranchStatus(pr=plain), "e2": BranchStatus()})
    assert not zippy.wanted([env], {"e1": BranchStatus(pr=replace(boxed(7), state="merged"))})
    # Or for another repository's, whose queue hasn't said where it is.
    other = Env.from_json(
        raw_env("e2", "sam/else", "running", repo="https://github.com/acme/gadgets")
    )
    assert not zippy.wanted([other], {"e2": BranchStatus(pr=boxed(7, stage="not queued"))})


def test_where_youve_said_zippy_is_is_where_its_asked(asked):
    calls, answers = asked
    answers[""] = said(41, 7)
    env = Env.from_json(raw_env("e1", "sam/in", "running"))
    unqueued = boxed(7, stage="not queued")
    statuses = {"e1": BranchStatus(pr=unqueued)}
    yours = "https://yours.example.com"
    # Whether or not the queue's comment has said, and in place of what it says.
    assert not zippy.wanted([env], statuses) and zippy.wanted([env], statuses, yours)
    assert zippy.placed([env], statuses, f" {yours}/ ")["e1"].queue == 2
    assert zippy.placed([env], {"e1": BranchStatus(pr=boxed(7))}, yours)["e1"].pr.place == 2
    assert [command.rsplit(" ", 1)[1] for _, command in calls] == [f"{yours}/api/queue"] * 2
    # Still only for a pull request with a merge queue's box under it.
    plain = PullRequest(7, "approved", f"{URL}7", queued=3, queue=22)
    assert not zippy.wanted([env], {"e1": BranchStatus(pr=plain)}, yours)
    # And what isn't the address of a site is asked nowhere.
    zippy.SEEN.clear()
    assert zippy.placed([env], statuses, "yours.example.com") == statuses and len(calls) == 2


def test_each_pull_request_gets_its_place_and_the_repository_how_long_the_line_is(asked):
    calls, answers = asked
    answers[""] = said(41, 7, 12)
    envs = [
        Env.from_json(raw_env("e1", "sam/in", "running")),
        Env.from_json(raw_env("e2", "sam/not-yet", "running")),
        Env.from_json(raw_env("e3", "sam/draft", "running")),
    ]
    waiting = boxed(8, stage="not queued", ticked=False)
    draft = PullRequest(9, "draft", f"{URL}9")  # no box under a draft
    statuses = {
        "e1": BranchStatus(pr=boxed(7), pushed=True),
        "e2": BranchStatus(pr=waiting),
        "e3": BranchStatus(pr=draft),
    }
    found = zippy.placed(envs, statuses)
    assert found["e1"] == BranchStatus(pr=boxed(7, place=2, queue=3), pushed=True, queue=3)
    assert found["e2"] == BranchStatus(pr=replace(waiting, queue=3), queue=3)  # not in the line
    assert found["e3"] == statuses["e3"]
    assert [env_id for env_id, _ in calls] == ["e1"]  # once for the repository
    # One its comment has as queued that Zippy has waiting to go in gets why, and no place,
    # and isn't in the queue.
    answers[""] = json.dumps(
        {
            "queue": {"owner": "acme", "repo": "widgets"},
            "entries": [{"position": 1, "pr": {"number": 41}}],
            "waiting": [{"pr": {"number": 7}, "reasons": [{"code": "pr_checks_pending"}]}],
        }
    )
    found = zippy.placed(envs, statuses)
    assert found["e1"].pr == boxed(7, queue=1, waiting=True, held=("waiting on checks",))
    assert not found["e1"].pr.in_queue
    assert found["e2"].pr == replace(waiting, queue=1)
    # Where Zippy can't be asked for a while, what it said last stands, so the comment
    # doesn't have it seem to go into the queue and out again.
    answers[""] = None
    assert zippy.placed(envs, statuses) == found
    seen, line = zippy.SEEN[REPO]
    zippy.SEEN[REPO] = (seen - zippy.STANDS_FOR, line)
    assert zippy.placed(envs, statuses) == statuses


def test_its_asked_from_an_environment_thats_running_and_another_if_that_one_cant(asked):
    calls, answers = asked
    envs = [
        Env.from_json(raw_env("e1", "sam/stopped", "stopped")),
        Env.from_json(raw_env("e2", "sam/waiting", "running")),
        Env.from_json(raw_env("e3", "sam/in", "running")),
    ]
    statuses = {
        "e1": BranchStatus(pr=boxed(6)),
        "e2": BranchStatus(pr=boxed(8, stage="not queued")),
        "e3": BranchStatus(pr=boxed(7)),
    }
    answers.update({"e3": None, "e2": said(6, 7)})
    found = zippy.placed(envs, statuses)
    # The one whose pull request is in the queue first, then another that's running.
    assert [env_id for env_id, _ in calls] == ["e3", "e2"]
    assert [found[e].pr.place for e in ("e1", "e2", "e3")] == [1, 0, 2]
    # With nowhere to ask from, or no answer, it's GitHub's word alone, once what Zippy
    # said last has had its while.
    answers["e2"] = None
    zippy.SEEN.clear()
    assert zippy.placed(envs, statuses) == statuses
    assert zippy.placed(envs[:1], statuses) == statuses


def test_each_pull_request_in_a_stack_gets_its_place_too(asked):
    _, answers = asked
    answers[""] = json.dumps(
        {
            "queue": {"owner": "acme", "repo": "widgets"},
            "entries": [{"position": 5, "pr": {"number": 4}}],
            "waiting": [{"pr": {"number": 5}, "reasons": [{"code": "pr_checks_pending"}]}],
        }
    )
    envs = [
        Env.from_json(raw_env("e1", "sam/top", "running")),
        Env.from_json(raw_env("e2", "sam/middle", "running")),
    ]
    # The top of the stack is a draft with no box of its own, and the queue's comment calls
    # both below it queued.
    top = PullRequest(6, "draft", f"{URL}6")
    bottom, middle = boxed(4), boxed(5)
    statuses = {
        "e1": BranchStatus(pr=top, stack=(bottom, middle, top)),
        "e2": BranchStatus(pr=middle, stack=(bottom, middle, top)),
    }
    found = zippy.placed(envs, statuses)
    for env_id in ("e1", "e2"):
        layers = found[env_id].stack
        assert layers[0] == boxed(4, place=5, queue=1)
        assert layers[1] == boxed(5, queue=1, waiting=True, held=("waiting on checks",))
        assert layers[2] == top
    # Its own is still the one in its stack.
    assert found["e2"].pr is found["e2"].stack[1] and found["e1"].pr is top


def test_a_queue_of_githubs_own_keeps_what_github_said(asked):
    _, answers = asked
    answers[""] = said(7, 12)
    env = Env.from_json(raw_env("e1", "sam/in", "running"))
    github_queued = replace(boxed(7), queued=5, queue=22)
    statuses = {"e1": BranchStatus(pr=github_queued, queue=22)}
    assert zippy.placed([env], statuses) == statuses


def test_it_says_whether_zippy_answered_or_there_was_nothing_to_ask_it_from(asked):
    calls, answers = asked
    answers[""] = said(7)
    env = Env.from_json(raw_env("e1", "sam/in", "running"))
    statuses = {"e1": BranchStatus(pr=boxed(7))}
    found, answered = zippy.place([env], statuses)
    assert answered is True and found["e1"].pr.place == 1
    # What it said last still stands in, but it didn't answer this time.
    answers[""] = None
    assert zippy.place([env], statuses) == (found, False)
    # With nothing running to ask it from, it wasn't asked at all.
    stopped = Env.from_json(raw_env("e1", "sam/in", "stopped"))
    asked_before = len(calls)
    assert zippy.place([stopped], statuses)[1] is None and len(calls) == asked_before
    # Nor with nothing to ask it about.
    assert zippy.place([env], {"e1": BranchStatus()}) == ({"e1": BranchStatus()}, None)
