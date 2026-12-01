<h1 align="center">oo</h1>

<p align="center">
  <b>Hop into your <a href="https://ona.com">Ona</a> environments by branch name.</b><br>
  No more copying UUIDs out of <code>ona environment list</code>: run <code>oo c login-fix</code> and you're in.
</p>

<p align="center">
  <a href="https://github.com/adamtrain/oo/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/adamtrain/oo/actions/workflows/ci.yml/badge.svg"></a>
  <img alt="Python 3.13+" src="https://img.shields.io/badge/python-3.13%2B-3776ab?logo=python&logoColor=white">
  <a href="https://github.com/astral-sh/uv"><img alt="uv" src="https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json"></a>
  <a href="https://github.com/astral-sh/ruff"><img alt="Ruff" src="https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json"></a>
  <a href="LICENSE"><img alt="License: CC0-1.0" src="https://img.shields.io/badge/license-CC0--1.0-lightgrey"></a>
</p>

```console
$ oo

Branch               Status     Active   PR               Changes
adam/login-fix       ● running  4m ago   #1234 open       unpushed
adam/billing-export  ○ stopped  2d ago   #1198 approved   3 uncommitted
adam/old-spike       ○ stopped  3w ago   #1102 merged

$ oo c login
→ Connecting to adam/login-fix · running
```

## Why oo

- **Branches, not UUIDs.** Name an environment by its branch, any unique part of it, its name or
  its ID. Leave your personal branch prefix off.
- **One glance at everything.** The list shows what's running, when you last used each
  environment, its pull request, and any work that isn't on GitHub yet.
- **A live view when you want one.** `oo ui` is the list, full screen and kept up to date, with
  a key for each thing you'd do to an environment and a flag on the ones that want a look.
- **Claude Code in every environment.** From `oo ui`, see what each environment has changed
  and what for, run Claude Code in tabs that carry on after you quit, and set several agents
  on a task at once.
- **Knows what you mean.** `oo c`, `oo open` and `oo claude` with no branch use the one running
  environment, or let you pick from a list. Typos get a "did you mean".
- **A fresh environment in one command.** `oo new` creates an environment the way you did last
  time and connects you to it, or opens it in your editor or the Claude app.
- **Doesn't make you wait.** Starting, stopping and deleting return straight away while Ona
  carries on in the background.
- **Quiet.** ona's own output stays behind a spinner with a timer. If something goes wrong, you
  see ona's error and any fixes it suggests.
- **Just a wrapper.** Everything goes through the `ona` and `gh` CLIs you already have set up.
  oo has no config file of its own. The exceptions are `oo claude`, which writes SSH host
  entries (see [docs/claude-desktop.md](docs/claude-desktop.md) for what it changes and how to
  undo it), and `oo ui`, which keeps your groups and settings beside your library.

## Install

You'll need [uv](https://docs.astral.sh/uv/) and the [Ona CLI](https://ona.com/docs), logged in.
The [GitHub CLI](https://cli.github.com) is optional; with it, the list shows each branch's pull
request.

```sh
uv tool install git+https://github.com/adamtrain/oo
```

That puts `oo` on your `PATH`. To hack on it, clone the repo and install it in editable mode, so
your changes take effect right away:

```sh
git clone https://github.com/adamtrain/oo && cd oo
uv tool install --editable .
```

If your branches share a prefix, tell oo in your shell profile so you can leave it off:

```sh
export OO_BRANCH_PREFIX=adam/
```

For tab completion of branch names, run `oo --install-completion` once.

## Usage

```sh
oo                            # list your environments
oo ui                         # …full screen and live, with a key for everything below
oo c login-fix                # SSH into the one on adam/login-fix, starting it if needed
oo c                          # …the only running one, or pick from a list
oo c login -- git status      # run one command instead of opening a shell
oo c --all -- git status      # …in every running one, one after another
oo open login -e cursor       # open it in Cursor (or set $OO_EDITOR)
oo claude login               # open a Claude Code session on it in the Claude desktop app
oo claude login --label Login # …and call it Login in the app's SSH picker
oo claude --clean             # take deleted environments out of the app's SSH connections
oo cp notes.md dist login:    # copy files and folders into the repo on adam/login-fix
oo cp login:out/report.csv .  # …or out of it
oo new                        # create an environment, pull main and SSH into it
oo new -n login-fix           # …named login-fix, so oo c login-fix finds it
oo new -b adam/fde-123        # …switch to that branch, starting it if GitHub has none
oo new -t open,ssh            # …open it in your editor, then SSH into it
oo new -t claude              # …open it in the Claude desktop app instead
oo new -t none                # …just create it
oo gh-hosts login             # sign gh in on it, with your GitHub CLI logins from this machine
oo gh-hosts --all             # …on every running one
oo bk-token login             # sign bk in on it, with your Buildkite CLI token from this machine
oo bk-token --all             # …on every running one
oo start login billing        # warm some up in the background
oo stop                       # stop the only running one (--all for every one)
oo rm old-spike               # delete one
ona env logs $(oo id login)   # hand an ID to any other ona command
```

### Naming an environment

Wherever oo asks for a branch, you can give:

1. An environment's ID or name
2. The full branch, like `adam/login-fix`, or the branch without `$OO_BRANCH_PREFIX`, like
   `login-fix`
3. The part after any other prefix, like `their-branch` for `sam/their-branch`
4. Any part of a branch or environment name, like `login`
5. The start or end of an ID

oo tries these in order and stops at the first that matches anything, so `login` means
`adam/login` even when `adam/login-fix` exists too. If a name still matches more than one
environment, oo lists them and asks which one you mean. In a script, with nobody to ask, it lists
them and stops instead.

When you have more than one environment on the same branch, lists also show when each was
created and the last 6 characters of its ID. Type those characters to name one directly, like
`oo c 0ffee1`.

### Running a command everywhere

`oo c --all` runs a command in every running environment, one after another, and shows what each
one prints as it goes:

```sh
oo c --all -- uv tool install ruff
```

Stopped environments stay stopped. The command runs over SSH as it does with `oo c login --`, so
it starts in the same folder and sees the same `PATH`. It gets no input, so it can't stop to ask
you anything. If it fails somewhere, oo says where, carries on with the rest, and exits with an
error at the end.

### Copying files

`oo cp` works like `scp`, with a branch where the host would go. The last path is where to copy
to, and paths in an environment are written `branch:path`:

```sh
oo cp notes.md login:              # into the repo's top folder
oo cp notes.md login:docs/         # into a folder in the repo
oo cp login:out/report.csv .       # out of the repo, into this folder
oo cp a.py dist/ login:tmp/        # several files and folders at once
oo cp :out.csv .                   # the only running environment, or pick from a list
```

Relative paths in an environment start in the repo, where `oo c` puts you, rather than in the
home folder. `~/` and `/` work as usual, and so do wildcards like `login:logs/*.log`. Folders copy without needing `-r`. A path starting with
`./`, `/` or `~` is always on your machine, so `./odd:name` names a local file with a colon in it.
Copies go one way at a time, between your machine and one environment.

### Reading the list

| | |
| --- | --- |
| **Status** | `●` running · `◐` starting · `○` stopped. Running environments come first, then the rest by when you last used them. |
| **Name** | Only when an environment on a branch has a name, like one made with `oo new -n`. An environment with no branch shows its name under Branch instead. |
| **ID**, **Created** | Only when two environments share a branch: the end of each one's ID, and when it was created. |
| **Active** | When Ona last saw activity in the environment. |
| **PR** | The newest pull request from the branch: draft, open, approved, changes req., merged or closed. The number links to it. |
| **Changes** | Uncommitted files, and `unpushed` when the environment's latest commit isn't on GitHub. |

Ona updates git details while an environment runs, so a stopped environment shows how things
were when it stopped.

### The full-screen list

`oo ui` shows the same list, full screen, and keeps it up to date: it asks Ona again every 10
seconds and GitHub every 60. Here the environments are in order of branch, A to Z, so each
stays where it is when it starts or stops. Nothing in it takes the screen away: SSH, the
library and each environment's details all open over the list, which carries on underneath.

The bottom line names the keys that do something where you are, most useful first, and `?`
shows them all. Keys are only ever named there: what's on the screen above says how things
stand. These act on the environment the cursor is on:

| Key | |
| --- | --- |
| `Enter` | Open the environment's [details](#an-environments-details): what it has changed, and Claude Code in it |
| `t` | SSH into it, in a terminal over the list |
| `l` | Start a prompt or task from your [library](#the-library) on it |
| `c` | Open it in the Claude desktop app, as `oo claude` does |
| `o` | Open it in your editor, `$OO_EDITOR` if you set one |
| `p` | Open its pull request in your browser |
| `s` | Stop it if it's running, or start it if it's stopped |
| `d` | Delete it, once you've said yes |
| `g` | Put it in a [group](#groups) of your own |
| `j` | Open the ticket its branch is named for, like `FDE-390` for `adam/fde-390-1`, once `OO_TICKET_URL` says where tickets live |

And these don't need one:

| Key | |
| --- | --- |
| `n` | Create an environment, from a form with `oo new`'s options set to what you used last. You stay in the list while it's made. |
| `r` | Ask Ona and GitHub again right now |
| `L` | Show everything oo has done since it opened |
| `,` | Open the [settings](#settings) |
| `q` | Quit. Claude Code sessions carry on in their environments. |

Under the list is more about the environment the cursor is on: what it wants of you, its
uncommitted files, its pull request's title with how its checks and reviews stand, and its
ticket. Its top right corner says how long the repository's merge queue is, like
`mq length 37`, whichever environment the cursor is on, for a repository that has one.
Under that is the last thing oo did, or what it's doing now. `L` shows everything it
has done since it opened, where most lines end with the command that does the same thing.

Anything oo shows that has an address opens it when clicked: a pull request's number or
link, a check's name, a ticket, and links in what people wrote.

**oo asks before anything is lost.** Deleting an environment, stopping one that has Claude
Code sessions going, ending a session and quitting while agents are at work all ask first,
and say what would go. Where something would, the answer is a capital `Y`, so that a `y`
typed out of habit does nothing.

A `▲` marks an environment that wants something of you, and the Attention column says what.
A pane too narrow for that column leaves it out, and the reason shows under the list instead.

| | |
| --- | --- |
| **idle 3h** | It's running, and nothing has happened in it for an hour or more |
| **merged** | Its pull request is merged, so it can probably go |
| **not pushed** | It's stopped, with uncommitted files or a commit that isn't pushed |
| **Claude needs you** | An agent there has asked you something, or a session has rung for you |

The same column says what Claude Code is up to there, without a `▲`: **2 working**, **2
sessions** when they're going but quiet, and **agents done**.

#### Pull requests

Beside each pull request's number, the list says how it stands, so that it needn't be kept
open in a browser to know:

| Column | |
| --- | --- |
| **PR** | Its number, linked, and `draft`, `merged` or `closed` if it's one of those. `-` for a branch with no pull request. |
| **CI** | `✕ 2` with how many checks have failed, `» running` while some are still going, `✓` when they've all passed. Only the checks its merge waits on count. In the merge queue it's `queued 3` instead: where it is in the queue, and nothing about its checks. |
| **Review** | `changes: alex`, `approved`, `stale approval`, `in review` or `1 commented`, then `2 open` if review threads are unresolved. In the merge queue it's `queued`, in green, and nothing else. It says how things stand and doesn't count approvals or who's still to answer: one approval that stands is `approved`. |

Only the checks a merge waits on count: the ones GitHub says are required of the pull
request, and any you've named in the [settings](#settings) as holding it up without being
required, which is `branch-freshness` to begin with. An optional check failing says nothing
here. A pull request with nothing required of it has all its checks counted.

A check counts as its latest run. One that's run again leaves its earlier runs on the commit,
often cancelled, and those say nothing about how things stand now.

An approval is **stale** once work has been pushed after it, and doesn't count as an
approval. Commits GitHub makes itself to bring the branch up to date with its base don't
make an approval stale.

These add to what gets a `▲`: **CI failing** (not on a draft, or in the merge queue),
**changes asked**, and **conflicts** with its base. A stale approval doesn't: the Review
column says so, and that's all. In green, and not flagged, is **ready to merge**: an
approved pull request that's passing and clear. A pull request in the merge queue adds
nothing to the Attention column: it's on its way.

Unresolved review threads are counted but don't hold a pull request up, since GitHub merges
with them open. A [setting](#settings) has them flagged as **2 threads** and kept out of
**ready to merge**. Either way, a thread that wants no answer can be
[ignored](#an-environments-details) until more is said in it.

When GitHub next answers, a minute later at most, oo tells you what's new: checks that have
finished, an approval, one gone stale, a request for changes, going into or coming out of
the merge queue, and new comments or review threads. While a pull request is in the merge
queue, GitHub is asked every 30 seconds.

A narrow pane drops columns in this order, so that the list still fits: Attention, Review,
Active, CI, Changes.

The SSH terminal is a real one, in a box. `ctrl+\` hides it and leaves the session running,
and `t` brings it back. It closes itself when you exit the shell. The mouse wheel scrolls back.
It's `xterm-256color` to what runs in it, and full-screen programs like `vim` get a page of
their own, so leaving one puts back what was there. Programs can't use the mouse in it.

#### Groups

Groups are your own way of sorting the list, like "Server Driven Inventory" for the
environments on that project. Ona knows nothing about them.

- `g` on an environment puts it in a group: pick one you have, type the name of a new one, or
  choose no group. An environment is in one group at a time.
- With any groups, the list has a heading for each, A to Z, and "No group" for the rest.
  The environments in a group are set in under its heading, each joined to it by a line.
- `g` on a group's heading renames it, and `d` deletes it. Its environments stay as they are.
- An environment you delete stays under its group while Ona is deleting it, and leaves the
  group once it's gone.

They're kept in `groups.json` in the same folder as your [library](#the-library), by
environment ID, so an environment stays in its group when its branch changes.
`ignored.json` beside it holds the review threads you've said to ignore.

#### Settings

`,` opens the settings, which are kept in `settings.json` in that folder too.

- **Keep bk signed in on every running environment.** Off to begin with. On, oo copies your
  Buildkite CLI token to each running environment when it opens, to any that start running
  later, and to all of them again as soon as the token expires and `bk` on your machine has
  renewed it. The log says when the token will next be refreshed. That's every running
  environment, whether or not it had a token before, so only turn it on if you'd trust them
  all with it. Without `bk` on your machine it does nothing, and the settings say so.
- **Go to what I start from the library.** On to begin with. On, starting a prompt or task
  takes you to it. Off, you stay where you were, and the list shows it running.
- **Treat unresolved review threads as blocking.** Off to begin with. Off, a pull request's
  unresolved threads are only shown. On, they flag it as wanting you, and it isn't called
  ready to merge until they're resolved.
- **Checks that block a merge without being required.** Their names, with commas between:
  `branch-freshness` to begin with. GitHub says which checks are required of a pull request,
  but not which hold it up some other way, so those are yours to name. They count along
  with the required ones, and no others do.

### An environment's details

`Enter` opens one environment, with tabs. Every key that acts on an environment in the list
does the same here, to this one: `t`, `l`, `c`, `o`, `p`, `s`, `d`, `g` and `j`.

The tabs are the top line. The first is named for the environment, with a `▲` if it wants
something of you, and is its overview:

- **Anything it wants of you** comes first, like a merged pull request.
- **Changes since main:** its own commits, what's uncommitted, and which files changed by how
  much. oo asks git in the environment over SSH each time, so this is what's there now,
  pushed or not. It compares with where the branch left `main` as the environment last saw
  it, and doesn't fetch. It says what isn't pushed. A stopped environment shows what Ona last
  saw.
- **Summary of changes:** a few lines from Claude on what the changes do, to remind you what
  each environment is up to. oo writes it the first time you open the environment and keeps
  it while `oo ui` is open. Whenever the changes move on, oo has it written again, with the
  last one left up to read meanwhile.

- **Environment:** its repository, branch, folder, ticket, pull request, when it was created
  and last active, and its ID, a line each.

While you're looking at an environment's details, oo asks again about all of it every
minute, and every 30 seconds while its pull request is in the merge queue.

An environment with a pull request has a tab for it next, named like `#1234 open ✕` with how
its checks stand, or `#1234 queued 3 of 22` in the merge queue. It holds what its page on
GitHub would tell you:

- **Whether it can merge**, and if not, everything that's in the way: a draft, conflicts,
  failed or running checks, changes asked for, an approval gone stale, reviews still needed
  and from whom, a base that has moved on. In the merge queue, it says where in the queue.
- **Checks:** how many failed, are running, passed and were skipped, with the failed and
  running ones named and linked. Passed ones are only counted, since there can be dozens.
  They're left out altogether once it's in the merge queue.
- **Reviewers:** each person and team, and whether they've approved, asked for changes,
  commented or are still being asked. A `stale approval` is one from before the latest work.
- **Unresolved threads**, each with its file and line and the start of what was said.
- **Conversation:** every comment, review and thread, oldest first. What a bot wrote is
  only mentioned.

`u` on that tab copies the pull request's link, `p` opens it, and `r` asks GitHub again.
Three more keys there deal with its loose ends:

| Key | |
| --- | --- |
| `a` | Have Claude Code address the unresolved review threads, in a new session in the environment: each one's file, line and what was said go in the prompt |
| `f` | Have Claude Code fix the failed checks, starting from their names and links |
| `i` | Choose review threads to ignore. An ignored thread isn't counted, listed as unresolved or handed to Claude, here or in the list, until someone says more in it. It's for the ones that want no answer and shouldn't be resolved either. |

`a` and `f` tell Claude not to push, and to say what it did. oo itself only reads pull
requests: it doesn't reply, resolve, approve or merge.

The summary is written by Claude Code on your machine, from the diff git gave in the
environment, with no tools. It uses the latest Haiku, for speed, unless you set
`OO_SUMMARY_MODEL`. Diffs over 60,000 bytes are cut short.

Every other tab is Claude Code. `n` opens a new session: oo SSHes into the environment and
runs the real `claude` there, in a terminal in the tab. It's Claude Code as you know it, with
its own prompts, slash commands and `/login`.

| Key | |
| --- | --- |
| `n` | Open Claude Code in a new session |
| `Enter` | Go into the tab. In a session, every key is then Claude Code's, and oo says so. |
| `ctrl+\` | Come back out of a session, to oo's keys |
| `[` `]` | Go to the previous or next tab |
| `x` | End the session or agent in the tab, once you've said yes |
| `u` | Copy what the tab is for: the summary, the pull request's link, the last link on a session's screen (such as the one `/login` gives you), or what an agent said |
| `r` | Check the changes again and rewrite the summary |
| `Esc` | Back to the list |

In a terminal or a session, keys held with option work as they do in a Mac's own terminals:
option+backspace deletes a word, option+left and option+right move by one, and
option+delete deletes the word ahead. Shift+enter starts a new line in Claude Code.

**Sessions outlive `oo ui`.** Each runs in a tmux session in the environment, so it carries on
when you go back to the list, quit oo or lose your connection. The next `oo ui` asks each
running environment what it has going, shows `2 sessions` beside it in the list, and gives
each session its tab back when you open the environment. They last until Claude Code exits,
you end one with `x`, or the environment stops. Without tmux in an environment, Claude Code
still runs, but ends when oo does.

A tab shows `»` while its session is drawing, which is what Claude Code does while it's
working. If Claude Code rings the terminal bell while you're elsewhere, its tab shows `▲`, the
list says "Claude needs you", and oo tells you. What it copies to the clipboard reaches
yours, and the mouse wheel scrolls back through the session.

Claude Code has to be installed in the environment and logged in there. The first time, run
`/login` in a session; `u` copies the link it shows. `OO_CLAUDE_ARGS` adds arguments to every
`claude` oo starts:

```sh
export OO_CLAUDE_ARGS="--permission-mode acceptEdits"
```

A [task](#tasks)'s agents are different: oo runs them, one to a tab, so that it can gather
what each says. An agent's tab is there to read: what Claude says and does as it goes. The
only thing to answer is what it puts to you. When it wants your say-so to use a tool, it
waits, and oo asks you:

| Key | |
| --- | --- |
| `y` | Allow it, this once |
| `a` | Allow it, and anything the same rule covers, for the rest of that agent's work. The rule is the one Claude Code suggests, like `Bash(git push:*)` or edits to files, and oo shows it. |
| `n` | Deny it. Claude is told you said no, and carries on from there. |

When an agent asks you a question, its choices come up the same way. Enter picks the one the
cursor is on. Where several can be picked, Enter ticks them and Done moves on. "Something
else…" lets you type an answer of your own, and "Don't answer" tells Claude so. `Esc` never
answers anything. A tab whose agent is waiting on you shows `▲`, and so does the list. Agents
end when oo does.

### The library

Your library is a folder of `.md` and `.txt` files, in folders of their own if you like. Each
is a prompt, or a task for several agents. It's `~/.local/share/oo` unless you set
`OO_PROMPTS`. oo reads the folder each time you press `l`, so a file you add or change is
there the next time.

A prompt is a file with something to ask in it:

```markdown
---
title: Review a pull request
description: read the diff, then the tests
---
Review pull request {{pr}} on {{branch}}.

Focus on {{focus=correctness and missing tests}}.
```

The lines between the dashes are optional. Without a `title`, a file is called by its first
`# heading`, or else by its name.

Write `{{name}}` wherever you'd fill something in each time, or `{{name=usual value}}` to start
it off. When you pick something, oo asks for each blank and shows how it will read. Blanks
with these names start as what oo knows about the environment:

| | |
| --- | --- |
| `{{branch}}` | Its branch, like `adam/login-fix` |
| `{{repo}}` | Its repository's name |
| `{{env}}` | Its Ona name, or else its branch |
| `{{pr}}`, `{{pr_url}}` | Its pull request, like `#1234`, and the link to it |

Then choose where a prompt goes:

- **Run in environment** starts Claude Code on it, in a session in the environment's details.
- **Type into Claude app** opens a new session on the environment in the Claude desktop app,
  with the prompt typed in. The app never sends a prompt from a link, so pressing Enter there
  is yours to do. A prompt over 12,000 characters is too long for a link, so oo puts it on
  your clipboard to paste.
- **Copy** puts it on your clipboard.

#### Tasks

A file with `## agent:` headings is a task. Each heading starts an agent, with a Claude Code
session of its own, and they all run at once:

```markdown
---
title: Self-review
description: three reviewers, then one verdict
---
You're reviewing the changes on {{branch}} against main. Don't change anything.

## agent: correctness
Look for bugs and edge cases.

## agent: tests x2
Look for behaviour that has no test.

## then
Merge these reviews into one list, most important first.
```

- What comes before the first heading starts every agent's prompt.
- `x2` after a name runs that many agents with the same prompt, called `tests 1` and `tests 2`.

A task can be run three ways:

- **Run 3 agents** has oo run them, each in a tab to watch. They're run by oo rather than
  being Claude Code's own screen, which is what lets oo gather their answers. With a
  `## then`, once every agent has finished, oo starts a Claude Code session with that text
  followed by what each agent said, which is where you carry on. Without one, oo puts what
  each said in a report tab.
- **One Claude Code session** starts Claude Code itself, in a tab that's kept, with the task
  as instructions: run these agents as subagents, all at once, then do what follows
  `## then`, or report what each said. You carry on in that session, and it outlives `oo ui`.
- **Type into Claude app** opens a new session on the environment in the Claude desktop app
  with those same instructions typed in, for you to send and carry on with there.

The agents share the environment's one checkout, so a task suits reading and reviewing better
than several agents editing at once. If you'd rather have Claude run its own subagents inside
a single session, an ordinary prompt that asks for that works too.

### Creating environments

`oo new` needs a project to create from and an environment class (a machine in a region) to run
on. Each defaults to whatever your newest environment used, so it usually does what you did last
time. To choose, use the options or set them in your shell profile:

| | Option | Variable | Takes |
| --- | --- | --- | --- |
| **Project** | `-p, --project` | `OO_PROJECT` | An ID or name from `ona project list` |
| **Class** | `-c, --class` | `OO_CLASS` | An ID from `ona environment list-classes`, or words that pick one out, like `frankfurt` or `tokyo m7i` |
| **Name** | `-n, --name` | | Up to 80 characters. oo finds it by this name, as it does by branch |
| **GitHub CLI logins** | `--gh-hosts` | `OO_GH_HOSTS` | Nothing as an option, `1` as a variable. Off unless you ask |
| **Buildkite CLI token** | `--bk-token` | `OO_BK_TOKEN` | Nothing as an option, `1` as a variable. Off unless you ask |
| **pesterchum** | `--pesterchum` | `OO_PESTERCHUM` | Nothing as an option, `1` as a variable. Off unless you ask |

| **Branch** | `-b, --branch` | | A branch on GitHub, or a new one to start, like `adam/fde-123` |

Class words prefer the classes the project offers, the same choices as Ona's region picker.

Once Ona has started the environment, oo runs `git pull origin main` in its repo, so you start
from the latest `main`. It does this for every new environment, with nothing to turn on, and
says whether it worked and how long it took. If the pull fails, oo shows what went wrong and
carries on, so you still get connected. Anything else the repo needs after a pull, like
`just pp`, is yours to run once you're in.

With `-b`, oo then switches to that branch. If GitHub has the branch, you get it, tracking
GitHub's. If not, oo starts a new branch of that name from the `main` it just pulled, and tells
you it did. The switch only happens once the pull has worked, so that a new branch starts from
the latest `main`. If the pull failed, oo leaves the environment on the project's default branch
and says so. After all that, oo connects to it.

To have [pesterchum](https://github.com/adamtrain/pesterchum) in each new environment, set
`OO_PESTERCHUM=1` in your shell profile. After the pull, whether or not it worked, `oo new` then
runs `uv tool install git+https://github.com/adamtrain/pesterchum` in the environment, from your
home folder there. `--pesterchum` does it for one environment, and `--no-pesterchum` skips it for
one. If the install fails, say because `uv` isn't in the environment, oo shows what went wrong and
connects anyway.

To have `gh` signed in on each new environment as it is on your machine, set `OO_GH_HOSTS=1` in
your shell profile. `oo new` then copies your `~/.config/gh/hosts.yml` to the same place in the
environment before connecting, making the folder if it isn't there. `--gh-hosts` does it for one
environment, and `--no-gh-hosts` skips it for one. If the copy fails, oo says so and connects
anyway. That file can hold your GitHub tokens, so only turn this on for environments you'd trust
with them. If `gh` keeps your token in your system's keychain instead, the file has no token in
it, and `gh` in the environment will still ask you to log in.

For environments you already have, `oo gh-hosts` does the same copy whenever you like, say after
logging in again on your machine. It replaces the environment's `hosts.yml` with yours:

```sh
oo gh-hosts                   # the only running environment, or pick from a list
oo gh-hosts login billing     # the ones you name, starting any that are stopped
oo gh-hosts --all             # every running one, leaving stopped ones stopped
```

If one copy fails, oo says which, carries on with the rest, and exits with an error at the end.

`bk`, the Buildkite CLI, works the same way, with `OO_BK_TOKEN=1` in your shell profile, or
`--bk-token` and `--no-bk-token` for one environment. It keeps its token in your system's
keychain rather than a file, so oo asks `bk` on your machine for the token, then has `bk` in the
environment sign in with it for the same organization. If either step fails, say because `bk`
isn't installed in the environment, oo says so and connects anyway. Only turn this on for
environments you'd trust with the token.

The copy doesn't last as long as your login does. After `bk auth login` in a browser, the token
expires about an hour after `bk` got it, and only your machine holds what renews it. oo says how
long each copy has left. A token you made yourself and gave to `bk auth login --token` lasts as
long as you set it to. Either way, `bk` there forgets it when the environment stops. `oo bk-token`
copies the token again whenever you need it:

```sh
oo bk-token                   # the only running environment, or pick from a list
oo bk-token login billing     # the ones you name, starting any that are stopped
oo bk-token --all             # every running one, leaving stopped ones stopped
```

## Settings

| Variable | |
| --- | --- |
| `OO_BRANCH_PREFIX` | Your branch prefix, e.g. `adam/`. Dimmed in the list and optional when typing. |
| `OO_EDITOR` | Default editor for `oo open` and `oo new -t open`: an alias from `ona environment list-editors`, like `cursor` |
| `OO_PROJECT` | Default project for `oo new` |
| `OO_CLASS` | Default environment class for `oo new` |
| `OO_GH_HOSTS` | Set to `1` to have `oo new` copy your GitHub CLI logins, `~/.config/gh/hosts.yml`, into each new environment |
| `OO_BK_TOKEN` | Set to `1` to have `oo new` copy your Buildkite CLI token into each new environment |
| `OO_PESTERCHUM` | Set to `1` to have `oo new` install pesterchum in each new environment, with `uv tool install` |
| `OO_PROMPTS` | The folder your library is in, with `oo ui`'s groups and settings, instead of `~/.local/share/oo` |
| `OO_CLAUDE_ARGS` | Arguments to add when `oo ui` runs Claude Code in an environment, like `--permission-mode acceptEdits` |
| `OO_TICKET_URL` | Where your tickets live, with `{}` where the ticket goes, like `https://example.atlassian.net/browse/{}`, for `j` in `oo ui` |
| `OO_SUMMARY_MODEL` | The model that writes each environment's summary in `oo ui`, instead of `haiku` |

## How it works

oo reads your environments with `ona environment list --format json`, then passes the matching
ID to `ona environment ssh`, `open`, `start`, `stop` or `delete`. It runs these with their output
hidden behind a spinner, and if one fails, it shows the `Error:` and "Possible resolutions" ona
printed. `oo c` and `oo open` start a stopped environment that way first, then replace themselves
with the ona process, so SSH gets your terminal to itself.

Pull requests and push status come from a single GitHub GraphQL query per repository, made
through `gh api`. It asks for each branch's newest pull request and whether each environment's
latest commit exists on GitHub. If `gh` isn't installed, oo skips that column. If the query
fails, oo says so and lists everything else. For `oo ui` the same query also asks for each
pull request's checks, its latest reviews with the commit each was of, its recent commits,
its review threads and its place in the merge queue. A pull request with more than a hundred
check runs is asked about again for the rest. The Pull request tab asks once more, for the
one pull request in full.

`oo cp` hands the copy to `scp`, using the `<id>.ona.environment` host names that
`ona environment ssh-config` sets up. It uses scp's original protocol (`-O`) rather than SFTP,
because Ona's SFTP server would leave the files owned by root. If ssh doesn't know those names yet, oo runs
`ona environment ssh-config` once and tells you it did.

`oo claude` sets up SSH the same way, then opens a `claude://code/new?ssh_host=…&ssh_folder=…`
link. That starts a new Claude Code session in the [Claude desktop app](https://claude.ai/download),
connected over SSH to the environment and starting in its repo. The app can't install its helper
over Ona's SFTP server, so `oo claude` sets up a second SSH host for each environment, with its own
key. [docs/claude-desktop.md](docs/claude-desktop.md) explains why, the security trade-offs, and how
to clean up.

The app adds a connection to its SSH picker the first time it opens an environment, called by
its long host name. From then on, `oo claude` names it after the environment's branch (or its
Ona name, if it has no branch), so you see `login-fix` there instead. A name you gave it in the
app stays. To choose one, pass `--label`.

The app remembers each environment it has connected to in its SSH picker. `oo rm` takes the
ones it deletes out of that list, and `oo claude --clean` takes out any left from environments
deleted some other way, after showing you which and asking (`--yes` skips that). Both edit the
app's `ssh_configs.json`, and only touch connections to environments (`*.claude.oo` or
`*.ona.environment`) that no longer exist. Stopped environments stay, with any names you gave
them. If the app is open, quit and reopen it to see the list update.

`oo new` notes which environments exist, runs `ona environment create`, and connects to the one
that wasn't there before. It then runs `git pull origin main` in the repo with
`ona environment exec`. With `-b BRANCH`, a second `exec` asks `git ls-remote` whether GitHub
has the branch, then fetches it and runs `git switch`, or runs `git switch -c` to start it. If
either step fails, oo warns and carries on.

`oo gh-hosts`, and `oo new` with `OO_GH_HOSTS` set, set up SSH as `oo cp` does, then send
`hosts.yml` down a single `ssh` connection that makes `~/.config/gh` and writes the file so only
you can read it.

`oo bk-token`, and `oo new` with `OO_BK_TOKEN` set, read your token, its organization and its
expiry from `bk auth token --json`. The token goes down a single `ssh` connection's stdin to
`bk auth login --org <org> --token <token>` in the environment, so it's never in a command line
on your machine, and oo then asks `bk` there for the token back to check that it kept it. With
no keychain in an environment, `bk` keeps the token in memory, under `/dev/shm`. oo leaves the
refresh token that renews your login where it is: Buildkite replaces it each time it's used, so
a copy would sign out whichever machine renewed second.

`oo ui` is built with [Textual](https://textual.textualize.io), which only that command loads.
It runs the same `ona`, `gh`, `bk` and `ssh` commands as the rest of oo, in the background, so
the list stays usable while they finish.

Its SSH terminal runs `ona environment ssh` on a pseudo-terminal of its own, with
[pyte](https://github.com/selectel/pyte) keeping track of what the screen should show.

For an environment's changes, oo runs one script over `ssh` that prints `git merge-base`,
`git log`, `git status` and `git diff` against where the branch left `origin/main`. For the
summary, it pipes those to `claude -p` on your machine, with `--tools ""` so that Claude can
only read what it's given, and `--no-session-persistence` so that nothing is kept.

A prompt goes to the Claude desktop app as `q` in the same `claude://code/new` link `oo claude`
opens.

A Claude Code tab runs `ssh -t` to the environment, on a pseudo-terminal like the SSH one,
with a command that starts or rejoins a tmux session there:
`tmux -L oo -f /dev/null new-session -A -s oo-1 claude`. `-L oo` is a tmux server of oo's own,
apart from any tmux you use there, and `-f /dev/null` keeps your tmux settings out of it. `-A`
joins the session if it exists, which is all that picking one up again takes. oo finds the
sessions in an environment with `tmux -L oo list-sessions`, and ends one with `kill-session`.

A task's agents are Claude Code too, run another way: one `claude -p` per turn over `ssh`,
through a login `bash` so that `claude` is on the `PATH`, with `--input-format stream-json`
and `--output-format stream-json` so that it talks JSON both ways. The prompt goes down stdin,
never on a command line, and each line that comes back is something Claude said or did. Later
turns add `--resume` with the session ID the first one reported.

`--permission-prompt-tool stdio` has Claude Code send anything that needs your say-so down
the same pipe, as a `control_request`, and wait for a `control_response` on stdin. Claude's
questions arrive the same way, as a request to use its `AskUserQuestion` tool, and your
answers go back inside the reply. Claude Code doesn't document these messages, though its own
SDKs speak them, so a new version of it could change them.

## Development

```sh
uv sync                         # set up the environment
uv run pytest                   # run the tests
uv run ruff check . && uv run ruff format .
uv run ty check                 # type-check
```

The tests fake both CLIs, so they run without Ona or GitHub.

```
src/oo/
├── cli.py       # the commands
├── envs.py      # environments, and finding one from what you typed
├── projects.py  # choosing a project and environment class for `oo new`
├── ona.py       # runs the ona CLI
├── github.py    # asks GitHub about branches through gh
├── buildkite.py # reads your Buildkite token through bk, and signs bk in on an environment
├── ssh.py       # copies files over ssh and scp, for `oo cp`, `oo new`, `oo gh-hosts` and `oo bk-token`
├── claude.py    # hands an environment to the Claude desktop app, for `oo claude`
├── tmux.py      # Claude Code sessions kept running in an environment, to come back to
├── headless.py  # runs Claude Code in an environment a turn at a time, for a task's agents
├── attention.py # which environments want a look, and why
├── changes.py   # what an environment has changed since main, asked of git there
├── summary.py   # what those changes are for, written by Claude Code here
├── prompts.py   # your library of prompts and tasks, and the blanks in them
├── store.py     # what `oo ui` keeps on this machine: your groups and settings
├── render.py    # everything you see
└── tui/         # `oo ui`
    ├── app.py       # the list, its keys, and what keeps it up to date
    ├── ops.py       # what the keys do, reported rather than printed
    ├── new.py       # the form for a new environment
    ├── details.py   # one environment's details: its changes, sessions and agents
    ├── help.py      # the keys, on ?
    ├── pr.py        # a pull request, as a few words in the list and as a page
    ├── kept.py      # Claude Code itself in a tab
    ├── session.py   # one of a task's agents in a tab
    ├── asking.py    # what an agent puts to you: may it use this tool, which of these
    ├── terminal.py  # SSH in a terminal over the list
    ├── library.py   # picking a prompt or task and filling it in
    ├── modals.py    # the small boxes: a question, the settings, a group, a name
    └── clipboard.py # copying a prompt
docs/
└── claude-desktop.md  # why `oo claude` needs its SSH workaround, and how to undo it
```

## License

[CC0 1.0](LICENSE). oo is dedicated to the public domain.

oo is an independent project and isn't affiliated with or endorsed by Ona.
