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
  and what for, run Claude Code in tabs that carry on after you quit, and set a swarm of
  agents on one job at once.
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
  undo it), and `oo ui`, which keeps your settings beside your library.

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
oo new -t none                # …just create it, and print its ID
oo new -t none -g Billing     # …in a group of yours
oo install --all              # put oo in every running environment, for its sessions to use
oo ls --json                  # the list as JSON, with each pull request's checks and reviews
oo sessions                   # the Claude Code sessions in every running one, and what each is doing
oo run login "Fix the build"  # start a Claude Code session on adam/login-fix, and leave it running
oo run login -p work/ticket -s task="Add the export"  # …on a prompt from your library
oo tell login 2 "Rebase onto main"  # tell its session oo-2 something, once it's at its prompt
oo said login 2               # what Claude last said in it
oo send login "The API changed"  # a message to every session in it, even ones mid-turn
oo send --all "main is broken"   # …to every session in every environment
oo guide                      # what a Claude Code session needs to know to use all this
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

An environment in a [group](#groups) is found by its own name, without the group's in front.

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
| **Status** | `●` running · `◔` starting · `○` stopped. Running environments come first, then the rest by when you last used them. |
| **Name** | Only when an environment on a branch has a name, like one made with `oo new -n`. An environment with no branch shows its name under Branch instead. |
| **ID**, **Created** | Only when two environments share a branch: the end of each one's ID, and when it was created. |
| **Active** | When Ona last saw activity in the environment. |
| **PR** | The newest pull request from the branch: draft, open, approved, changes req., merged or closed. It's changes req. while someone who asked for changes hasn't been asked to review again. The number links to it. |
| **Changes** | Uncommitted files, and `unpushed` when the environment's latest commit isn't on GitHub. |

Ona updates git details while an environment runs, so a stopped environment shows how things
were when it stopped.

### The full-screen list

`oo ui` shows the same list, full screen, and keeps it up to date: it asks Ona again every 10
seconds and GitHub every 60. Here the environments are in order of branch, A to Z, so each
stays where it is when it starts or stops. An environment on `main` that's less than 5 minutes
old says `main (new)`: Ona takes a while to say which branch a new one has been put on, so it
may be off `main` already. Nothing in it takes the screen away: SSH, the
library and each environment's details all open over the list, which carries on underneath.

The bottom line names the keys that do something where you are, most useful first, and `?`
shows all the ones that work there, with what each does: in the list, the list's and those
for what the cursor is on, and in an environment's details, those for the tab that's
showing. Keys are only ever named there: what's on the screen above says how things stand.
These act on the environment the cursor is on:

| Key | |
| --- | --- |
| `Enter` | Open the environment's [details](#an-environments-details): what it has changed, and Claude Code in it |
| `o` | [Open it somewhere](#opening-an-environment): Claude Code, a terminal, your editor, its pull request or its ticket |
| `l` | Open your [library](#the-library): send a prompt or a swarm to it, or write and change them |
| `g` | [Its pull request on GitHub](#on-github): have GitHub merge it itself, update its branch, or open it |
| `s` | Stop it if it's running, or start it if it's stopped |
| `d` | Delete it |
| `G` | Put it in a [group](#groups) of your own |

And these don't need one:

| Key | |
| --- | --- |
| `n` | Create an environment, from a form with `oo new`'s options set to what you used last. You stay in the list while it's made. |
| `r` | Ask Ona and GitHub again right now |
| `m` | [Write a message](#messages-under-the-list) to your agents: all of them, or the ones you choose |
| `M` | Hide the messages your agents send each other, or show them again |
| `h` | Hide the merged pull requests in [stacks](#stacks), or show them again |
| `L` | Show everything oo has done since it opened, and the messages agents were sent in that time |
| `,` | Open the [settings](#settings) |
| `p` | Look in on [your pet](#your-pet), if you keep one |
| `S` | [Shut down for the day](#shutting-down-for-the-day): end every session and stop every environment, until you start up again |
| `q` | Quit. Claude Code sessions carry on in their environments. |

Under the list is more about the environment the cursor is on: what it wants of you, its
uncommitted files, its pull request's title with how its checks and reviews stand, and its
ticket. Its top right corner says how long the repository's merge queue is, like
`mq length 37`, whichever environment the cursor is on, for a repository that has one.
When syncing with Ona, GitHub or Zippy fails, or its turn is skipped because the last is
still going, the corner says in amber how long it's been since it last worked, like
`GitHub synced 2m 05s ago`, counting up each second until it works again.

What oo is doing right now shows at the end of the top line, by a spinner. News and anything
that went wrong come up as notifications that go away by themselves. `L` shows everything oo
has done since it opened, where most lines end with the command that does the same thing.
`/` searches it as you type: each word you type has to be in one word of a line, as it's
typed or as its letters in order, so `stp idl` finds `Stopped sam/idle`, and is lit up there.
`Enter` keeps what you searched for, and `Esc` lets it all back. `Tab` narrows the log to
what's to do with one environment or group, messages and all, or lets everything back.

Anything oo shows that has an address opens it when clicked: a pull request's number or
link, a check's name, a ticket, and links in what people wrote.

#### Messages under the list

The bottom third of the list is what the Claude Code sessions in your environments have sent
each other with [`oo send`](#sessions-that-work-together), and what you've sent them: OOCP,
the oo communication protocol. It has only the messages to do with the environment the
cursor is on, from it or to it, or, on a group's heading, with any environment in the group,
and its title says whose they are. Each environment is called what it's called now, in messages from
before too, and one that moves to another branch keeps its messages. Each message is a line or two, of when it was sent, who
it's from, who it's to, and how it starts:

```
▸ 10:42  fde-120 oo-1 → fde-121 oo-2  The export API is v2 now. Rebase onto main before you
  push, and tell me when the migration is in…
▸ 10:44  you → everyone  main is broken, don't rebase yet
<all> █
```

Where agents send each other something longer, Claude Code on your machine puts what it
comes down to for you, watching them, in about two lines, the quickest Claude doing it. That
shows in italics, so it isn't taken for what was written, and is kept in `gists.json` beside
your library for a month, so it isn't asked for again. Until it's there, or if Claude can't
be asked, the message shows as it starts. What you send and what's sent you are never put
another way.

Click a message to read all of it, as it was written, and again to fold it away. The wheel scrolls. A message
that went to several agents shows once, to "everyone", a branch, a group or an environment,
and says who was given it when it's open. One you sent is from "you", and one a session
wrote you with `oo send --person` is to "you", and comes up as a notification too.

The line under them is where you write one, as in a chat. `m` puts you on it, or a click
does. What's in the angle brackets is who it's going to, `<all>` to begin with: every
session in every running environment. `Tab` lists everyone it could go to instead, to move
over with `↑` `↓` or `Tab` and choose with `Enter`: all of them, each group, each
environment, and each session by itself, with how many agents that is right now. `Enter`
sends what you've written and leaves you there to write the next, and `Esc` goes back to
the list. It's sent as `oo send` from your machine would send it, so it reaches a session
at its prompt at once and one that's at work within a step or two. The log says who got it.

Messages arrive as they're sent, over the connection oo keeps to each running environment,
whether the session they're for has read them yet or not. When oo opens, it shows the last
20 each environment has from before. `M` puts the messages away and gives the list the room,
and `M` again brings them back: oo remembers which you left it at. `L` has every message sent
while oo was open, from and to every environment, among what oo did, in italics where Claude
has put it another way, to click open in the same way.

`C` clears the log and deletes the messages: in each running environment at once, and in a
stopped one when oo next reaches it, so they don't come back when oo opens again. That
deletes them for the agents too, so `oo inbox` no longer has them, and forgets their gists. A message still waiting
for its session to be handed it reaches it first, and is deleted after. When you last
cleared them is kept in `cleared.json`, beside your library.

**oo asks before anything is lost.** Stopping and deleting an environment, ending
a session, shutting down and quitting while agents are at work all ask first, and say what would go, like
the Claude Code sessions that stopping an environment ends. Where something would, the
answer is a capital `Y`, so that a `y` typed out of habit does nothing. Starting a stopped
environment loses nothing, so `s` starts it at once.

#### Opening an environment

`o` asks where to open the environment: move to a place and press `Enter`, or press its key.
The first is a new Claude Code session, so `o` twice starts one.

| Key | |
| --- | --- |
| `o` | A new Claude Code session in it, in a tab of its [details](#an-environments-details) |
| `c` | The Claude desktop app, as `oo claude` does |
| `t` | A terminal over what you're looking at, SSHed into it |
| `e` | Your editor, `$OO_EDITOR` if you set one |
| `p` or `g` | Its pull request on GitHub, in your browser |
| `P` or `G` | Every pull request in its [stack](#stacks) on GitHub, bottom first, when it's on one |
| `j` | The ticket its branch is named for, like `FDE-390` for `adam/fde-390-1`, once the [settings](#settings) or `OO_TICKET_URL` say where tickets live |

A place it can't be opened is greyed out, and says why under it: it has no pull request, say.

A `▲` marks an environment that wants something of you, and the Attention column says what.
A pane too narrow for that column leaves it out, and the reason shows under the list instead.
What's about the environment goes left of a `──`, and what's about its pull request goes to
the right, with an Attention column of its own: a `▲` is for either.

| | |
| --- | --- |
| **idle 3h** | It's running, and nothing has happened in it for an hour or more |
| **merged** | Its pull request is merged |
| **not pushed** | It's stopped, with uncommitted files or a commit that isn't pushed |
| **Claude needs you** | An agent or a session there has stopped at something only you can answer |

What Claude Code is up to there has a column of its own, Agents, which shows once there's a
session or an agent anywhere and never raises a `▲` by itself: **1 waiting**, **2 working**,
**2 sessions** when none of them is in the middle of a turn, and **done**. A stopped
environment says **2 to resume** when stopping it ended sessions that
[come back](#an-environments-details) once it's running.

#### Pull requests

Beside each pull request's number, the list says how it stands, so that it needn't be kept
open in a browser to know:

| Column | |
| --- | --- |
| **PR** | Its number, linked, and `draft`, `merged` or `closed` if it's one of those. The number is blue while GitHub is set to [merge it itself](#on-github), and while it's in the merge queue. `-` for a branch with no pull request. |
| **CI** | `✕ 2` with how many checks have failed, `» running` while some are still going, `✓` when they've all passed. Only the checks its merge waits on count. In the merge queue it's `queued 3` instead: where it is in the queue, and nothing about its checks. A queue that isn't GitHub's has its own word in place of `queued`, and no place unless [it can be asked](#zippy). Then `no auto-update`, like `✕ 2 · no auto-update`, for one you've left out of [automatic updates](#updating-a-branch) while those are on. |
| **Review** | `changes: alex`, `approved`, `stale approval`, `in review` or `1 commented`, then `2 open` if review threads are unresolved. In the merge queue it's `queued`, in blue, and nothing else. It says how things stand and doesn't count approvals or who's still to answer. It's `approved` once an approval that stands is all the review GitHub wants before merging: while it still wants a code owner's, or another, it's `in review`. `changes` names whoever asked for changes and hasn't been asked to review again since: once they have, they're one more still to answer, and it's `in review`. |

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
**changes asked**, and **conflicts** with its base. Changes are asked for until you ask
whoever wanted them to review again, whatever GitHub goes on saying of the pull request
itself. A stale approval adds nothing: the Review column says so, and that's all. In green, and not flagged, is **ready to merge**: an
approved pull request that's passing and clear. A pull request in the merge queue adds
nothing to the Attention column: it's on its way. Nor is one GitHub is set to merge itself
said to be ready, since it goes without you.

Unresolved review threads are counted but don't hold a pull request up, since GitHub merges
with them open. What gets a `▲` is the comments in them that are new to you, as
**2 new comments**. A comment is new if:

- it's someone else's,
- it was made after your latest comment on the pull request, in any thread or under it, and
- you haven't put a reaction on it.

Comments under the pull request itself are new the same way and count along with them. So
replying anywhere on the pull request, or reacting to a comment, is how you say you've seen
it.

What a bot says is sorted first, by Claude Code on your machine, with the model that writes
[summaries](#an-environments-details). Some of it is a review: a finding, a question,
something to change. The rest is a report: what was reviewed, how the tests went, where the
preview is, that it still needs someone's approval. One bot leaves both, so it's what a comment says that tells them apart, not
who wrote it. Only the first kind counts, in a thread or under the pull request:

- Some bots only ever report, so what they say under the pull request is never counted or
  sorted: Greptile's summary, since its findings are in threads, the merge queue's comment,
  coverage, who maintains the files, checks passing and needing approval.
- Nothing a bot said counts until it's been sorted, so nothing is flagged and then taken
  back. That's a few seconds after GitHub mentions it.
- A thread that's all a bot's, with nothing in it for you to do, is set aside as if you'd
  [ignored](#an-environments-details) it: not counted, not listed, not handed to Claude.
  It's back as soon as anyone says more in it, and you can bring it back yourself.
- Claude is asked about each comment on its own, a few at once, so that it can't mistake one
  for another.
- Where Claude can't tell, or can't be asked, the comment counts. Where its answer isn't
  clear, it's asked again the next time GitHub is.
- Each comment is sorted once, and again only if the bot rewrites it. What was made of it
  is kept in `judged.json`, until its pull request is merged or closed. A newer oo that
  asks Claude differently sorts them all again: the file says which instructions it was
  sorted under, as a few characters that stand for them.

A person's comments always count, and are never sorted. A [setting](#settings) has threads only counted, with nothing flagged, or has
every unresolved one flagged as **2 threads** and kept out of **ready to merge**. Whichever
it is, a thread that wants no answer can be [ignored](#an-environments-details) until more
is said in it.

When GitHub next answers, a minute later at most, oo tells you what's new: checks that have
finished, an approval, one gone stale, a request for changes, going into or coming out of
the merge queue, GitHub no longer being set to merge it itself, and new comments or
review threads. GitHub is asked once a minute, and no more often whatever changes, the merge
queue included. Its turn is skipped if it's still being asked from the minute before. `r`
asks it now, and its next turn comes a minute after that.

A narrow pane drops columns in this order, so that the list still fits: Agents, the
environment's Attention, the pull request's, Review, Active, CI, Changes.

#### Stacks

A pull request is in a stack when it's to be merged into another's branch, or another into
its own. An environment on one has a row for each pull request in the stack, bottom first,
with the environment's own on the row of the one its branch is on, marked `◂`. What's about
the environment isn't repeated: the other rows have only their pull request. Environments
on the same stack share its rows, each beside its own pull request. Where two pull
requests are stacked on the same one, the newer comes straight after it, set in, and the
older follows once that's done with. The `──` between the two sides becomes a bracket around a
stack's rows, from a `┌─` on its first to a `└─` on its last, so two stacks one after the
other are told apart.

The cursor is still on one environment: up and down go from one to the next, past rows with
none. It covers the environment and its own pull request, and the rest of the stack more
faintly. Under the list goes every pull request in the stack, a line each, with the
environment's own in bold. What's new on any of them is said as it is for an environment's
own, as `#9 in the stack on sam/busy`, and oo updates the branch of any of yours in it
whose checks fail, as it does an environment's own.

A merged pull request stays in its stack, in purple, until the whole stack has merged, even
once GitHub has had the next one merge into main instead: oo keeps what it's seen stacked
on what in `stacked.json`, until each is done with.

`h` hides the merged ones, and `h` again brings them back: oo remembers which you left it
at. Hidden, there's no sign of them in the list, under it, or in what `g` and `o` offer to
do with the stack. A stack with one pull request left looks like no stack at all, and one
that forked at a merged pull request looks like two. An open one is never lost by it: where
a fork would leave one with no environment on it, what's left stays in one bracket. An
environment whose own pull request has merged still shows it, on a row of its own, or with
the rest of the stack if no other environment is on any of that. It's only what's shown:
they're in the stack on GitHub all the same, and what oo does by itself goes by that.

##### Unstacking what has merged

GitHub keeps stacks of its own, the ones `gh stack` and its site make, and a merged pull
request stays in its stack there too. While it does, the rest can't have their branches
updated one at a time. A [setting](#settings), off to begin with, has oo take merged ones
out: with three in a stack and the first merged, the other two are left stacked together,
and with two, the other is left on its own.

GitHub can't take just one out. It unstacks every pull request that hasn't merged, and
leaves the merged ones in the old stack by themselves. So oo has it do that, and then stack
the rest again, in the same order, as a new stack with a new number. If GitHub turns down
the first step, nothing has changed. If the second fails, oo tries it again at once, and
then every minute. What's to go back together is kept in `parted.json` from before the first step until
the second is done, so an `oo ui` that's closed in between finishes the job when it's next
opened, even with the setting since turned off. oo says so when they're left apart, and
looks at how GitHub has them before each try, so it doesn't undo anything you've done
yourself since. If GitHub turns it down 5 minutes running, oo leaves it to you, with the `gh stack link`
that does it.

oo only touches a stack once it's looked the same for a minute, since GitHub rebases the
rest itself when one merges, and only if every open pull request in it is yours and none is
in a merge queue or set to merge itself, which GitHub won't unstack. If GitHub won't
unstack one 3 times, oo leaves it be until it's next opened.

With the setting on, the list goes by GitHub's stacks too. Once a merged pull request isn't
in a stack there with the open ones, because you unstacked it yourself, say, or they were
only ever built on one another's branches, oo forgets it was stacked with them and it goes from
the list. An open one that was only listed for being stacked with it goes as well, if
no environment is on it.

##### On GitHub

`g` asks what to do about the environment's pull request: move to one and press `Enter`, or
press its key. What can't be done as things stand is greyed out, and says why under it.

| Key | |
| --- | --- |
| `a` | Have GitHub merge it itself once it can, or stop it doing that. In the merge queue, take it out. |
| `m` | [Update its branch](#updating-a-branch) from its base, once checks have failed, to have them run again |
| `u` | Leave it out when oo updates branches itself, or put it back |
| `o` or `p` | Open it on GitHub, in your browser, as `o` then `p` does |

For a pull request in a [stack](#stacks), the menu has two parts: what to do about one
pull request, which starts on the environment's own, and what to do about the whole stack.
`←` and `→`, or `1` to `9`, aim the first part at another, and the heading over it shows
which. The same keys in capitals are the second part: `A` has GitHub merge every open one in it once it can, or stops it merging any of
them, `M` updates the branches of those whose checks have failed, `U` leaves them all out
of oo's updates or puts them back, and `O` opens them all. Nothing in a stack is set to
merge until all of it that's open is approved, one at a time or all at once: `a` and `A`
say which aren't yet. Turning it off is never held up.

`a` is GitHub's own **Enable auto-merge**: the pull request merges once it's approved and
everything required of it has passed, the way you last merged in that repository, or the
way the repository usually does. Where there's a merge queue, that's joining it. While
it's on, the pull request's number is blue in the list, as it is in the merge queue. oo
asks first where `a` does something at once: for one that's already approved and passing
where there's a queue, which goes straight in, and for one in the queue, which loses its
place. Elsewhere GitHub turns down one that's ready as it stands, having nothing to wait
for, and oo says so.

Some repositories run a merge queue of their own in place of GitHub's, and put a comment
under each pull request with a box to tick: ticking it puts the pull request in the queue
once it's approved and passing, and unticking it takes it out. Where a pull request has
that comment, `a` ticks or unticks its first box, and everything else is as above: its
number is blue while the box is ticked, and oo asks first for one that's approved and
passing. oo tells the comment by its being a program's, with a box in it on or under a
line that names the merge queue, and goes by nothing else in it to find it.

Such a queue doesn't tell GitHub where a pull request is in it, or how long the queue is:
for [Zippy](#zippy), oo can ask the queue itself. What the comment says of the pull request
is the rest, where it has a line that starts by naming the merge queue and then gives a
word for where things have got to. While that word is `queued`, `testing` or `failed`, the pull
request is in the queue, and is treated as one in GitHub's is: the CI column has the word
in place of its checks, nothing is flagged, its branch is left alone, and `a` asks before
taking it out. It's `failed` while the queue's own checks have failed on it, which the
queue tries again or lets it go for: the word is amber then, and oo says so, with what
failed. The box doesn't come into whether it's in the queue: the queue unticks it itself
as it comes to merge one, when `a` has nothing left to untick and says so. With any other
word, or none that oo can read, a ticked box is only a request to go in, as auto-merge is.
When the queue lets a pull request go, oo says it's out of the merge queue, with the first
sentence of the rest of that line for why, like `it's out of the merge queue: potential
merge conflict with the base branch`. It doesn't say so of one you took out yourself.

The latest comment with such a box is the one oo goes by, since the queue can be asked to
post its comment again.

Such a queue lets go of a pull request that new commits are pushed to, and [updating its
branch](#updating-a-branch) pushes one. So when oo updates the branch of a pull request
whose box is ticked, by itself or because you asked, and the queue unticks the box within
five minutes, oo ticks it again and says so. It doesn't if anything else has been pushed
to the branch since, or if you've changed the box yourself with `a`.

##### Zippy

Zippy is one such queue. Where a pull request is in its line, and how long the line is,
are on Zippy's own site, which lets an Ona environment in as itself and nobody from
outside. So oo asks it from inside one of the repository's environments that's running,
over SSH, each time it has asked GitHub: the top line says `syncing Zippy` meanwhile. Then
a pull request in the queue has its place after the queue's word for it, like `queued 3`,
the corner under the list says how long the line is, like `mq length 78`, and taking one
out says what place it loses.

There's nothing to set up. Where the site is comes from the queue's comment, which links
to the pull request's page there while it's in the queue: oo takes the address from that
link, where it's a plain `https` one on the line that says where the pull request has got
to, and ends in the pull request's own number. It keeps the address while it runs, so the
corner goes on saying how long the line is once your pull request is out of it.

That link is only there while a pull request is in the queue. To have oo know where Zippy
is from the start, and say how long the line is with nothing of yours in it, give the
address in the [settings](#settings), as **Where Zippy is**: it's what oo goes by when
it's there. It's asked only where a pull request has the queue's box under it.

The environment tells the site who it is, which goes from `ona` to `curl` inside the
environment and doesn't come back to your machine. With no environment running to ask
from, or no answer, the list has the queue's word alone. `oo ls --json` asks Zippy the
same way, for each pull request's place in the queue.

##### Updating a branch

Once checks its merge waits on have failed, `g` then `m` has GitHub update the pull request's branch
from its base, as the **Update branch** button on its page does. That starts its checks
again, which is the way past one that failed for being behind, or for no good reason. It's
only done if the branch is still at the commit oo last saw, and never in the merge queue.

The base is merged in, which leaves approvals standing: the commit is GitHub's own, and
changes nothing a reviewer looked at. A [setting](#settings) has it rebase instead. GitHub
has no setting of a repository's to go by: its button does whichever you chose last.

Another [setting](#settings) has oo do it without being asked, within a minute of a check
failing, for as long as `oo ui` is open. It keeps to pull requests you opened, since an
environment can be on someone else's branch, and leaves alone a draft and one with
conflicts. A pull request still failing after 5 updates running is left to you, and oo
says so: how many is a [setting](#settings) too. The count starts again once its checks
pass, or when you update it yourself. `g` then `u` leaves one pull request out of it, or puts it
back, and that's remembered until it's merged or closed. The list says `no auto-update` in the
CI column of one that's left out. It's the pull request that's left out, not the environment: a
new one from the same branch is updated like any other.

GitHub says no when the base has nothing new, and oo passes that on: the checks need
running again some other way. With oo updating branches itself, it updates that one once
its base moves on, and being told no doesn't count towards the updates running. The
environment's own copy of the branch is behind after an update, so pull there before
pushing more.

The SSH terminal is a real one, in a box. `ctrl+\` hides it and leaves the session running,
and `o` then `t` brings it back. It closes itself when you exit the shell. The mouse wheel scrolls back.
It's `xterm-256color` to what runs in it, and full-screen programs like `vim` get a page of
their own, so leaving one puts back what was there. A program that asks for the mouse gets
your clicks and drags.

#### Groups

Groups are your own way of sorting the list, like "Server Driven Inventory" for the
environments on that project.

- `G` on an environment puts it in a group: pick one you have, type the name of a new one, or
  choose no group. An environment is in one group at a time.
- With any groups, the list has a heading for each, A to Z, and "No group" for the rest.
  The environments in a group are set in under its heading, each joined to it by a line.
- `G` on a group's heading renames it, and `d` deletes it. Its environments stay as they are.
- `oo new --group Billing` puts the environment it creates in that group, making the group if
  it's new. An `oo ui` that's open shows it there the next time it asks Ona what you have.
- The form for a new environment has a drop-down of your groups, and "No group". It starts on
  the group whose heading the cursor is on, or the one the environment under the cursor is in.
- An environment you delete stays under its group while Ona is deleting it.

An environment's group is the start of its name on Ona: one named `Exports API` in the group
`Billing` is `Billing / Exports API` there, and one with no name of its own is `Billing /`.
So a group is the same wherever it's looked at from: `oo ui` on any machine, `oo ls`, Ona's
own dashboard, and the Claude Code sessions in your environments, which can
[see and change names and groups](#names-and-groups) with oo as you can. Nothing about
groups is kept on your machine, and `oo ui` shows a change made anywhere else the next time
it asks Ona what you have. That has a few consequences:

- A name can't have ` / ` in it, and a `/` in a group's name becomes a `-`.
- Ona's names stop at 80 characters, group included. `oo ui` shortens an environment's own
  name to fit a group, and `oo group` and `oo new` say so and stop instead.
- A group is its environments. One with nothing in it lasts for as long as the `oo ui` it
  was made in is open.

An oo from before this kept groups in `groups.json` beside your [library](#the-library).
The first time this one lists your environments it renames each of those on Ona to put its
group in front, says how many it moved, and sets the file aside as `groups.moved.json`.

`ignored.json` beside it holds the review threads you've said to ignore, `judged.json` what
Claude made of each bot's comment, and `manual.json` the pull requests you've left out of
[automatic updates](#updating-a-branch). `parted.json` is there only while oo has pull
requests to [stack again](#unstacking-what-has-merged).

oo forgets what's in those once nothing wants it: when `oo ui` starts, and every 15 minutes
while it's open. It asks GitHub about every thread, comment and pull request it remembers,
and drops the ones GitHub says are done with: a thread that's resolved or deleted, and
anything on a pull request that's merged or closed. What GitHub won't tell of stays. Hidden
files left by a write that was cut short go too, once they're an hour old. The log says what
was forgotten, when anything was.

An environment Ona no longer lists goes the same way: out of the Claude desktop app's SSH
connections. One you delete from `oo ui` goes at once, and one
deleted anywhere else goes at the next of these. If Ona lists nothing at all, nothing is
dropped: that's likelier you signed in somewhere else than every environment gone.

#### Settings

`,` opens the settings, which are kept in `settings.json` in that folder too.

- **Keep bk signed in on every running environment.** Off to begin with. On, oo copies your
  Buildkite CLI token to each running environment when it opens, to any that start running
  later, and to all of them again as soon as the token expires and `bk` on your machine has
  renewed it. The log says when the token will next be refreshed. That's every running
  environment, whether or not it had a token before, so only turn it on if you'd trust them
  all with it. Without `bk` on your machine it does nothing, and the settings say so.
- **Go to what I start from the library.** On to begin with. On, starting a Claude Code
  session from your library takes you to it. Off, you stay where you were, and the list shows
  it running. What you send to [the background](#the-background) never takes you anywhere.
- **Unresolved review threads.** What they are to you, of three:
  - **Only count them.** They show in the Review column, and that's all.
  - **Flag comments that are new to me.** What it is to begin with. A comment in one that's
    someone else's, made since you last commented on the pull request and with no reaction
    of yours, flags it as wanting you. So does one like it under the pull request. A bot's
    only counts once Claude has found something in it for you to do. It can still be ready
    to merge.
  - **Treat them as blocking.** Any unresolved thread flags it as wanting you, and it isn't
    called ready to merge until they're resolved.
- **Checks that block a merge without being required.** Their names, with commas between:
  `branch-freshness` to begin with. GitHub says which checks are required of a pull request,
  but not which hold it up some other way, so those are yours to name. They count along
  with the required ones, and no others do.
- **Update a pull request's branch when its checks fail.** Off to begin with. On, oo
  [updates the branch](#updating-a-branch) of any pull request of yours whose checks have
  failed, without being asked. It pushes a commit to your branch each time, so it's yours
  to turn on.
- **Updates running before a pull request is left to you.** 5 to begin with. How many times
  oo updates one pull request's branch itself, with its checks failing again after each,
  before it stops and says so. 0 is as many as it takes.
- **Rebase to update a branch, rather than merge.** Off to begin with. Off, a branch is
  updated by merging its base in, which leaves approvals standing. On, it's rebased onto
  its base, which rewrites its commits: oo counts approvals from before as stale, and
  GitHub may dismiss them. It goes for `g` then `m` as well as for the updates oo makes itself.
- **Take merged pull requests out of their stacks.** Off to begin with. On, once one in a
  GitHub stack of yours has merged, oo [unstacks it](#unstacking-what-has-merged) and keeps
  the rest stacked together.
- **Where your tickets live.** Empty to begin with. The address of a ticket, with `{}`
  where its name goes, like `https://example.atlassian.net/browse/{}`. It's what `o` then
  `j` opens for the ticket a branch is named for. Left empty, `OO_TICKET_URL` says where,
  if it's set.
- **Where Zippy is.** Empty to begin with. The address of [Zippy](#zippy)'s site, like
  `https://zippy.example.com`, for a merge queue that's Zippy's and not GitHub's: oo asks
  it where your pull requests are in the queue, and how long that is. Left empty, oo goes
  by the link in Zippy's comment under a pull request, which is only there while it's in
  the queue.
- **Arguments for Claude Code.** None to begin with. Whatever you'd add to `claude`, like
  `--permission-mode acceptEdits`: every Claude Code that `oo ui` runs in an environment is
  given them, after any in `OO_CLAUDE_ARGS`. A prompt or swarm can [add its
  own](#where-its-sent-and-what-runs-it).
- **Keep a pet.** Off to begin with. On, [a pet](#your-pet) lives in the lower right corner
  of the list. Off again, it goes, and turning it back on starts a new one from an egg.

#### Your pet

Tick **Keep a pet** in the settings, and an egg is put in the lower right corner of the
list, over whatever's there, kept in `pet.json` in the same folder. It hatches 5 minutes later and lives on your work:

- **Food.** Each pull request of yours that merges is a meal, two hearts of four, and the
  log says it ate it. It loses a heart every 6 hours, whether or not oo is open.
- **Fun.** A pull request of yours being approved cheers it up a heart. It loses one every
  4 hours.
- **Growing up.** It's a baby when it hatches, a child after 3 pull requests and grown after
  10. Snacks keep it fed, but only pull requests make it grow.
- **Its mood.** It sleeps while none of your environments is running, is unwell while 4 or
  more pull requests of yours have failing checks, is hungry with no food left and glum with
  a heart of fun or less, and is eager while something in the list wants a look.

It never dies: left alone, it's only hungry and glum till you come back. `p` opens it close
up, to give it a snack, play with it, or call it something other than Pip. When the list
is narrower than 90 columns, or too short to hold it, it's out of sight, carrying on all the
same, and `p` still opens it.

### An environment's details

`Enter` opens one environment, with tabs. Every key that acts on an environment in the list
does the same here, to this one: `o`, `l`, `g`, `s`, `d` and `G`. The ones about no
environment in particular work here too: `b`, `L`, `,`, `S` and `q`.

The tabs are the top line. The first is named for the environment, with a `▲` if it wants
something of you, and is its overview:

- **Anything it wants of you** comes first, like a merged pull request.
- **Unresolved threads:** the review threads on its pull request that nobody has resolved,
  if there are any. Each has who started it, its file and line, how many have replied, how
  many of its comments are new to you, like `2 new`, and the start of what was said. `↑` and `↓` move over them, and `Enter` expands the one the
  cursor is on to all that was said in it, replies included, or collapses it again. A click
  on one does the same. What a bot wrote is only mentioned until it's expanded. A merged or
  closed pull request's threads aren't listed.
- **Changes since main:** its own commits, what's uncommitted, and which files changed by how
  much. oo asks git in the environment over SSH each time, so this is what's there now,
  pushed or not. It compares with where the branch left `main` as the environment last saw
  it, and doesn't fetch. It says what isn't pushed. A stopped environment shows what Ona last
  saw.
- **Summary of changes:** a few lines from Claude on what the changes do, to remind you what
  each environment is up to. oo writes it the first time you open the environment and keeps
  it while `oo ui` is open. Whenever the changes move on, oo has it written again, with the
  last one left up to read meanwhile. `r` has it written again whenever you like, and
  clears the last one at once to show that it is.

- **Environment:** its repository, branch, folder, ticket, pull request, when it was created
  and last active, and its ID, a line each. The pull request's link is followed by how it
  stands, like `open ✕` with how its checks came out, or `queued 3 of 22` in the merge
  queue.

While you're looking at an environment's details, oo asks again about all of it every
minute.

Four more keys in the overview deal with its pull request's loose ends, and with whether it
does what its ticket asks. The first three use prompts from [your library](#the-library), and
do nothing until you've put one on them: until then they aren't named along the bottom or
listed by `?`. With one prompt on a key, the key uses it. With several, it asks which. See
[on a key](#on-a-key).

| Key | |
| --- | --- |
| `a` | Have Claude Code address the unresolved review threads, with a prompt you've put on `a` |
| `f` | Have Claude Code fix the failed checks, with a prompt you've put on `f` |
| `v` | Have Claude Code check the work against the ticket its branch is named for, with a prompt you've put on `v`. Only on a branch named for a ticket, like `adam/fde-390-1`. |
| `i` | Choose review threads to ignore. An ignored thread isn't counted, listed as unresolved or handed to Claude, here or in the list, until someone says more in it. It's for the ones that want no answer and shouldn't be resolved either. A bot's thread that oo set aside itself is there too, marked `set aside`: stop ignoring it to bring it back. |

`a` and `f` tell Claude not to push, and to say what it did. oo itself only reads pull
requests, but for [updating a branch](#updating-a-branch): it doesn't reply, resolve,
approve or merge.

The summary is written by Claude Code on your machine, from the diff git gave in the
environment, with no tools. It uses the latest Haiku, for speed, unless you set
`OO_SUMMARY_MODEL`. Diffs over 60,000 bytes are cut short.

Every other tab is Claude Code. `o` twice opens a new session: oo SSHes into the environment and
runs the real `claude` there, in a terminal in the tab. It's Claude Code as you know it, with
its own prompts, slash commands and `/login`.

| Key | |
| --- | --- |
| `o` `o` | Open Claude Code in a new session |
| `Enter` | Go into the tab. In a session, every key is then Claude Code's, and oo says so. |
| `ctrl+\` | Come back out of a session, to oo's keys |
| `[` `]` | Go to the previous or next tab. `Shift+Tab` and `Tab` do the same. |
| `x` | End the session or agent in the tab |
| `u` | Copy what the tab is for: the summary, the last link on a session's screen (such as the one `/login` gives you), or what an agent said |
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

**Sessions come back after their environment stops.** Ona stops an environment by itself
once nothing has been connected to it for as long as its timeout allows, and oo's
connections are what keep yours up. So with oo closed overnight,
or your laptop asleep, the environments stop and their sessions end with them. oo keeps
what each environment had going in `sessions.json`, beside your library, as it hears of it.
When it next finds the environment running, started since then, it starts each session it
lost again in the background: the same tab, with the same name, its conversation where it
left off and the arguments it was first started with. That goes for an environment you
stopped with `s` too, and the question `s` asks says so.

A session that was back at its prompt waits there as it did. One that was in the middle of
a turn, or waiting on you, when oo last heard from it gets this from oo as its next message,
and carries on:

> You were interrupted: your environment was stopped and has been started again, so
> anything you had running in the background is gone. Please continue where you left off.
> If you had already finished, just say where things stand.

The last sentence is there because the turn may have ended after oo stopped listening and
before the environment stopped, which oo can't know. oo says in a notification and in the
log which sessions came back and which were told to carry on.

What doesn't come back is a session you ended with `x`, one whose Claude Code you exited,
one with no conversation on record, and one whose conversation Claude Code can no longer
find, which oo names. If the environment can't be reached, the sessions stay kept, and `r`
tries again. What's kept for an environment is forgotten once the environment is deleted.

**Sessions say what they're doing through Claude Code's hooks.** oo starts each session with
hooks of its own, on its command line, so nothing in the environment's settings changes. They
record whether the session is in the middle of a turn, waiting on you, or back at its prompt,
and oo hears of it within a second or so, whether or not you have the session open: it keeps
one connection open to each running environment, and what changes there comes down it. A tab
shows `»` while its session is working. When one stops for your leave to use a tool, or with
a question, its tab shows `▲`, the list says "Claude needs you", and oo tells you.

oo goes by the hooks and nothing else. A session an earlier oo started has none, so it shows
no state until it's ended and started again. And Claude Code runs no hook when you turn a
tool down or interrupt a turn with `Esc`, so a session you leave that way goes on saying what
it said before, until you next send it something.

What a session copies to the clipboard reaches yours, and the mouse wheel scrolls back
through it. Clicks and drags go to Claude Code when it's using the mouse, as it does full
screen. When it isn't, dragging over text copies it.

Claude Code has to be installed in the environment and logged in there. The first time, run
`/login` in a session; `u` copies the link it shows. `OO_CLAUDE_ARGS` adds arguments to every
`claude` oo starts:

```sh
export OO_CLAUDE_ARGS="--permission-mode acceptEdits"
```

What you send to [the background](#the-background) is different: oo runs it as agents of its
own, one to a tab, so that it can keep what each says. An agent's tab is there to read: what Claude says and does as it goes. The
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

### Shutting down for the day

An environment that's running costs money whether or not anything is happening in it, and
`oo ui` keeps a connection open to each one, so Ona never finds them idle enough to stop by
itself. `S`, in the list or in an environment's details, shuts all of it down: it ends every
Claude Code session, stops every environment that's running, and from then on asks nothing
of Ona, GitHub or any environment until you start up again.

It asks first, and says what's at stake: how many environments and sessions, and by name
the sessions in the middle of a turn, the ones waiting on you, and any that can't come back.
With nothing to lose, `y` shuts down. Otherwise:

| Key | |
| --- | --- |
| `w` | Shut down when they finish: wait for every turn that's going to end, then shut down. The list carries on underneath, and `Y` or `n` still work while it waits. |
| `Y` | Cut them short now |
| `n` | Cancel |

While it's shut down, oo is asleep, and that's all there is on screen: its eyes shut, how
long it's been, the environments it stopped with what was going in each, and about how many
environment-hours haven't been run since. Nothing else works. `q` quits, and oo opened again
is still asleep: what it stopped is kept in `asleep.json`, beside your library, until it's
back.

`Enter` starts up. It starts every environment that shutting down stopped, all at once and
with no choosing among them, and in each starts its sessions again as they were: the same
tabs, with the same names, each with its conversation where it left off and the model, effort
and other arguments it was first started with. You don't have to open them: they're started
in the background, and the list is back once the last one is.

**A session cut short is told so, and carries on.** One that was in the middle of a turn, or
waiting on you, gets this from oo as its next message, with the two times filled in:

> This session was ended at 2026-12-02 18:04 UTC by a routine end-of-day shut down to save
> compute, and its environment has been started again at 2026-12-03 08:06 UTC. Nothing went
> wrong.
>
> Your last turn was cut off part-way. Before carrying on:
> - The last tool call may not have run, or may have half-finished. Check the actual state
>   (files, git status) instead of assuming either way.
> - Anything you had running in the background is gone: dev servers, watchers, background
>   shells, subagents. Start again whatever you still need.
> - Time has passed. CI runs, pull requests and remote branches may have moved.
>
> Then continue what you were doing. If your last turn was instead interrupted by the user
> before the shut down, don't continue: say where things stand and wait.

A session that was back at its prompt is told nothing, and waits there as it did.

What doesn't come back:

- **Whatever was running in an environment besides the conversation.** Dev servers, watchers
  and anything a session had going in the background end when the environment stops. A
  session that's told what happened is told to start them again.
- **oo's own agents.** One at work in [the background](#the-background) is cut short for
  good, and shows as cut short in what oo has run. The question says how many there are.
- **A session with no conversation on record.** oo knows which conversation a session is in
  from a hook it starts it with. One that an earlier oo started has no such hook, so oo
  looks its conversation up among the ones Claude Code says are running, and it comes back
  with the arguments new sessions get now, not its own. One oo can't place either way is
  named in the question as one that won't come back.
- **An environment deleted while oo was asleep.** It's skipped, and oo says so.

If Ona can't stop an environment, it stays listed with why, and `s` asks again. If one can't
be started, or reached once it has, the rest come back and oo stops there:

| Key | |
| --- | --- |
| `Enter` | Try again, for the ones that aren't back |
| `W` | Wake up without them. They're left as they are, and their sessions aren't brought back. |
| `q` | Quit, still shut down |

Shutting down isn't the only way sessions come back. An environment that Ona stops by
itself, or that you stop with `s`, has its sessions
[started again](#an-environments-details) when oo next finds it running. The difference is
that starting up starts the environments too, and tells a session that was cut short more
about what happened.

### The library

`l` opens your library: the prompts you use again and again, and your swarms. A **prompt** is
something to ask Claude. A **swarm** is several agents on one job at once, each with its own
part of it. Each has its own list, and typing narrows both down.

An empty library offers to start one: a new prompt, a new swarm, or a few of each to start
from. Typing is for narrowing down, so what's done to them is on keys with ctrl held:

| Key | |
| --- | --- |
| `Enter` | Use the one under the cursor: fill in its blanks, and send it |
| `ctrl+n` | Write a new prompt |
| `ctrl+g` | Put together a new swarm |
| `ctrl+e` | Change the one under the cursor |
| `ctrl+y` | Start a new one from a copy of it |
| `ctrl+d` | Delete it. Its file goes for good. |

Beside each one is what oo makes of it: its file, its agents, its blanks, where it's sent,
the model that runs it and the effort that model puts in.

#### Prompts

Writing a prompt, you give it a name, which is its file: `review/pr` is `pr.md` in a folder
called `review`. A title and a few words about it are optional. Then where it's sent, the
model that runs it and how much effort that model puts in, and under those, what it asks.

Write `{{name}}` wherever you'd fill something in each time, or `{{name=usual value}}` to start
it off. `ctrl+f` puts a blank in where the cursor is. When you use a prompt, oo asks for each
blank and shows how it will read. Blanks with these names start as what oo knows about the
environment:

| | |
| --- | --- |
| `{{branch}}` | Its branch, like `adam/login-fix` |
| `{{repo}}` | Its repository's name |
| `{{env}}` | Its Ona name, or else its branch |
| `{{pr}}`, `{{pr_url}}` | Its pull request, like `#1234`, and the link to it |
| `{{threads}}` | Its pull request's unresolved review threads: where each is, who started it and what they said |
| `{{checks}}` | Its pull request's failed checks: each one's name and its link |
| `{{ticket}}`, `{{ticket_url}}` | The ticket its branch is named for, like `FDE-390` for `adam/fde-390-1`, and the link to it once the [settings](#settings) or `OO_TICKET_URL` say where tickets live |
| `{{evidence}}` | A folder in the environment that nothing has used yet, like `/tmp/oo-evidence/20261204-093005-a1b2c3`, for an agent to leave screenshots, logs or a report in. See [the background](#the-background). |

`{{threads}}` and `{{checks}}` run to many lines, so they aren't fields to type in: oo fills
them in from what an environment's details have read of its pull request, and says so when it
knows of none. `{{ticket}}` is oo's to fill in too, from the branch's name.

#### Swarms

A swarm is put together from its parts rather than written out:

- **The job**: what it's all for, and anything every agent should know. Each agent is told
  this first.
- **The agents**: a list of them. Each has a name, how many of it to run, and what it's for.
  `ctrl+g` adds one and `ctrl+r` removes the one you're on. Three of an agent called `tests`
  run as `tests 1`, `tests 2` and `tests 3`, each asked the same thing. Each also has a model
  and an effort, which are the swarm's until you choose others for it. An agent with its own
  says so in the list, and keeps them when the swarm's change.
- **Once they've all answered**: optionally, what to make of their answers, like merging
  them into one list.

Blanks work anywhere in it, as they do in a prompt.

The agents share the environment's one checkout, so a swarm suits reading and reviewing better
than several agents editing at once.

#### Where it's sent, and what runs it

Every prompt and swarm says where it's sent, and you choose when you write it. That choice
comes first when you use it, with the cursor on it, and the others are beside it:

- **The background.** oo runs it and keeps what comes of it, while you get on with something
  else. A prompt is run by one agent. A swarm's agents all run at once, and if it says what
  to make of their answers, one more agent is given them and does that. See [the
  background](#the-background).
- **A Claude Code session** in the environment, in a tab of its details that carries on
  after you quit. A swarm goes as instructions to one session: run these agents as
  subagents, all at once, then make of their answers what was asked.
- **The Claude app.** A new session on the environment in the Claude desktop app, with it
  typed in for you to send. A swarm is one prompt that sets the whole swarm out. Over 12,000
  characters is too long for a link, so oo puts it on your clipboard to paste.
- **Your clipboard.**

Each also says which model runs it: Fable, Opus, Sonnet or Haiku. It's Opus unless you choose
another. And how much effort that model puts in: low, medium, high, extra high or max. It's
high unless you choose another. A swarm's model and effort are for the session that makes
something of its agents' answers, and for every agent that hasn't its own. You can change
both for the once when you use it, which leaves an agent with its own as it is. Sent to one
Claude Code session, a swarm asks that session to start each such agent as a subagent on its
model and at its effort.

#### On a key

A prompt or a swarm can also be on a key in an environment's overview. **Hotkey**, when you
write it, is none, `a`, `f`, `v` or any of them together:

- **`a`** is for its pull request's unresolved review threads. Put `{{threads}}` where the
  prompt should say what they are.
- **`f`** is for its pull request's failed checks. Put `{{checks}}` where it should list them.
- **`v`** is for the ticket its branch is named for, to check the work against. Put
  `{{ticket}}` where the prompt should say which, and `{{ticket_url}}` for the link to it.
  With `{{evidence}}` as well, and sent to the background, what the agent leaves to show
  for each check comes back to you.

Each choice names its blank. While something on a key hasn't the blank for it, a warning
under what it asks says it won't be told what the key is about, and `ctrl+t` puts the blank
in where the cursor is. It can be saved without: a prompt may as well tell Claude to look
them up itself.

Pressing the key uses the prompt as it would be used from the library, with its blanks
filled in from the environment, and sends it where it says it's sent. You're only asked
anything if it has a blank oo can't fill in. With several on one key, you choose between
them first. A key with nothing on it does nothing, and oo has no prompt of its own for
any of them: the few to start from include one for each.

Arguments for Claude Code are out of the way until you want them: `ctrl+o` brings them out
when you're writing, for anything else you'd add to `claude`, like `--permission-mode plan`.
They come after the ones in your [settings](#settings) and in `OO_CLAUDE_ARGS`. Something that
has them shows them when you use it, to change for that once.

#### The background

What you send to the background is run by oo, on agents of its own in the environment, and
you stay where you are. The list shows the environment at work, and tells you when it's done
or wants your say-so for something.

`b` shows everything that's been sent there, newest first, with how each stands and what it
came to beside it: what a prompt's agent said, or for a swarm what was made of its agents'
answers, with what each of them said underneath.

| Key | |
| --- | --- |
| `Enter` | Go to it in its environment's details, where its agents' tabs are |
| `u` | Copy what it said |
| `o` | Open the evidence oo copied from it |
| `d` | Forget it |

A prompt or swarm with an `{{evidence}}` blank is given a folder in the environment that
nothing has used yet. Once it's done, oo looks in that folder, and if the agent left anything
there, copies it all to this machine with `scp`, into `evidence` beside your library. What it
came to then says how many files there are and where, and `o` opens the folder. An agent that
says it took a screenshot has to have left it there for you to see it. A folder that's missing
or empty copies nothing.

What each came to is kept in `ran.json`, beside your library, so it's still there to read
the next time you open `oo ui`. The agents themselves end when oo does: one that was still
working is shown as cut short.

#### As files

Your library is a folder of `.md` and `.txt` files, in folders of their own if you like:
`~/.local/share/oo` unless you set `OO_PROMPTS`. `oo ui` reads the folder each time you press
`l`, so you can as well write them in an editor. A prompt is a file with something to ask in
it:

```markdown
---
title: Review a pull request
description: read the diff, then the tests
send: run
model: opus
effort: high
---
Review pull request {{pr}} on {{branch}}.

Focus on {{focus=correctness and missing tests}}.
```

The lines between the dashes are optional, and any that oo doesn't read are left as you wrote
them. Without a `title`, a file is called by its first `# heading`, or else by its name.
`send` is `background`, `run`, `desktop` or `copy`: without it a swarm goes to the background
and a prompt to a Claude Code session. `model` is `fable`, `opus`, `sonnet` or `haiku`,
`effort` is `low`, `medium`, `high`, `xhigh` or `max`, and `args` is anything more for Claude
Code. `keys` puts it [on a key](#on-a-key) in an environment's overview: `threads` for `a`,
`checks` for `f`, or `threads, checks` for both.

A file with `## agent:` headings is a swarm:

```markdown
---
title: Self-review
description: three reviewers, then one verdict
send: background
---
You're reviewing the changes on {{branch}} against main. Don't change anything.

## agent: correctness
Look for bugs and edge cases.

## agent: tests x2
model: sonnet
effort: low

Look for behaviour that has no test.

## then
Merge these reviews into one list, most important first.
```

What comes before the first heading is the job, `x2` after a name runs that many of the
agent, and what follows `## then` is what to make of their answers. A `model` or an `effort`
line straight under an agent's heading is that agent's own, in place of the swarm's.

### Sessions from the command line

Everything `oo ui` does with a Claude Code session has a command too, for a script to use,
or for a Claude Code session on your machine that looks after the ones in your environments.
They're the same sessions: one started here has its tab in `oo ui`, and one started there
can be told something from here.

```sh
oo sessions                         # every running environment's sessions
oo sessions login --json            # one environment's, as JSON
oo run login "Fix the failing test" # start one, and print its name: oo-2
oo run login -p work/ticket -s task="Add the export" --label Export
oo tell login 2 "Rebase onto main first"
oo said login 2
```

A session is named by what `oo run` printed, like `oo-2`, by its number, or by what it's
called in `oo ui`.

**`oo sessions`** lists them with what each is doing, as its
[hooks](#an-environments-details) last said: at its prompt, working, or waiting on you. With
`--json` those are `idle`, `working` and `waiting`, and `null` for a session an earlier oo
started, which has no hooks to say. With no branch it asks every running environment. A
stopped one has nothing running, and isn't started to find that out.

A session's hooks first speak as its conversation starts, and Claude Code can stop before
that, at a screen of its own that only a person gets it past. `oo sessions` reads the screen
of a session that has yet to begin, and says which it's at: **needs signing in**, **needs
setting up**, which is the first-run screens that lead to signing in, or **asks about
trust**, which is whether the folder is one to trust. With `--json` that's `needs`, as
`sign-in`, `setup` or `trust`. [`oo new --trust`](#creating-environments) answers the last
ahead of time. A Claude Code that's signed in by a token in the environment stops at none
of them.

**`oo run`** starts a session and leaves it running, as `o` `o` does with nobody looking. It
starts a stopped environment first, and prints the session's name once Claude Code is up. If
Claude Code ended as soon as it started, it fails and says so. If the session is up but
hasn't begun within a few seconds, `oo run` says what it's stopped at, the same way
`oo sessions` does, so that whoever started it knows it's waiting on a person.

An environment is for one session: one piece of work, which you can follow. So `oo run`
won't give an environment that has a session a second one. It says which session is there
and how to send it the work with [`oo send`](#sessions-that-work-together). `--another`
starts a second one beside it all the same. `oo ui` is as it was: `o` opens as many as you
like.

What the session is asked is one of:

- **Something you type**, as `oo run login "Fix the build"`. `-` reads it from stdin, for
  anything long. With nothing, the session starts at its prompt.
- **A prompt or swarm from [your library](#the-library)**, with `--prompt` and its file's
  name, like `review/pr`, or its title. It's asked as `oo ui` would ask it sent to a Claude
  Code session: on its model, at its effort, with its arguments after the ones in your
  [settings](#settings). The blanks oo knows are filled in from the environment: its branch,
  repository, pull request and ticket. Each of the rest is yours, as `--set name=value`, and
  `--set name=-` reads the value from stdin. Nobody is there to ask, so a blank with nothing
  to fill it in fails before anything starts, and so does a `--set` for a blank the prompt
  hasn't got. `{{threads}}` and `{{checks}}` stay empty here: only an environment's details
  read those.

`--label` is what the session is called in `oo ui`: without one, a prompt's title, or
`Claude 3`.

**`oo tell`** types something at a session's prompt and sends it, as you would. `-` reads it
from stdin. It only types at a session that's back at its prompt. One in the middle of a turn
can stop for your say-so at any moment, and what was typed would answer that instead of
reaching Claude. So when the session is working, waiting on you, or has no hooks to say,
nothing is sent, and `oo tell` fails and says which. `--wait 600` gives it that many seconds
to finish first, and types the moment it's back. `--now` types whatever the session is doing,
which is yours to answer for. What's told is pasted, so its new lines don't send it early.

**`oo said`** prints what Claude last said in a session. It's read from the conversation
Claude Code keeps in the environment, so it's all of what was said, however long, and not
what's left on the session's screen. `--json` adds what the session is doing.

**`oo ls --json`** is the list, as `oo ui` knows it: each environment's ID, branch, phase,
ticket and [group](#groups), its uncommitted files, whether its latest commit is on GitHub,
what it wants of you, and its pull request with how its checks and reviews stand. The names
in it stay put, where a table's columns wouldn't.

What each of these has to say to a person goes to stderr. Only the answer goes to stdout:
the JSON, a session's name, or what Claude said.

### Sessions that work together

A Claude Code session in one environment can't see into another. With oo in each of them,
and your Ona token there for it to use, any session can list the rest, start more, and send
them messages: the same commands as above, run from inside an environment. Nothing sits in
the middle. A session's oo talks to Ona, and to the environment a message is for, directly.

Two things have to be in an environment for that:

- **oo itself.** `oo new --oo` installs it with `uv tool install`, from this repository,
  and the form in `oo ui` has it ticked unless you untick it. An environment without uv
  has that installed first, with [uv's own installer](https://docs.astral.sh/uv/), under
  your home folder there. `OO_OO=1` in your shell profile does it every time from the
  command line. For environments you already have, **`oo install --all`** installs it in
  every one that's running, and `oo install fde-121 fde-122` in the ones you name,
  starting any that are stopped. It's the latest oo each time, in place of whatever is
  there, so the same command brings them up to date. For each environment it says whether
  `ona` and your token are there too, and which ones lack them. Where your token for Claude
  Code is in an environment, it also has Claude Code there start past its
  [first-run screens](#creating-environments), as `--trust` does in a new one, and says
  where it did.
- **Your Ona token, as `OO_ONA_TOKEN`.** An environment's own `ona` is signed in as the
  environment, and sees only itself. Make a personal access token in Ona, and keep it as an
  Ona secret of that name, which Ona hands every environment as a variable. Wherever oo
  runs and finds it, on your machine too, it gives it to each `ona` it runs, for as long as
  that command lasts. oo never writes it anywhere, and never signs `ona` in with it. It's
  your whole account to whatever runs in an environment that has it, so it's for
  environments whose sessions you'd trust with that. Ona gives a new secret to the
  environments that are already running as well. A Claude Code session that began before
  the secret did has no variable for it, so oo there asks a shell that logs in afresh,
  which has.

A session needs telling only that oo is there. **`oo guide`** prints the rest for it: how
environments and sessions are named, the commands, how a message arrives, and what's expected
of whoever gets one. `oo --help` sends a session there. A session that was running before
oo was installed may not have it on its path: tell that one to run `~/.local/bin/oo guide`.
It also started without the hooks that hand it a message in the middle of a turn, so it's
reached only at its prompt, and Claude Code judges each oo command it runs, until it's
ended and started again from oo.

```sh
oo me                                  # which environment and session this is
oo send fde-121 "The export API is v2 now"        # every session in that environment
oo send fde-121 -s oo-2 "Is the migration in?"    # one session in it
oo send --branch adam/fde-121 "Rebase, please"    # every session in every environment on a branch
oo send --all "main is broken, don't rebase yet"  # every session, everywhere
oo send --person "The migration is in"            # from a session, to you
oo send fde-121 -                      # …with the message read from stdin
oo inbox                               # the messages this session has been sent
```

An environment is named as it is everywhere in oo: by its branch, or its name, or any part
that picks out just one. A session never has to know an ID.

#### Names and groups

Sessions see how your environments are arranged, and can arrange them: an environment's
name says what it's for, and its [group](#groups) which piece of work it's part of. Both are
kept on Ona, so what a session changes shows in your `oo ui`, and what you change there is
what a session sees.

```sh
oo ls --json                           # every environment: branch, name, group, phase…
oo groups                              # every group, and the environments in each
oo name "FDE-122 exports API"          # name the environment this is run in
oo name fde-122 "FDE-122 exports API"  # …or another
oo name fde-122 --none                 # take its name away
oo group "Exports epic"                # put the environment this is run in in a group
oo group fde-121 fde-122 "Exports epic"       # …or others. A new name makes the group
oo group fde-122 --none                # take one out of its group
oo group --rename "Exports epic" "Exports"    # rename a group, for everything in it
oo send --group "Exports epic" "main moved"   # a message to every session in a group
```

A session can name and group any environment, its own or another, as you can from your own
machine. When somebody else renames or regroups a running environment with `oo name` or
`oo group`, its sessions are sent a message that says what it's called now and how to reach
it. `oo me` says the name and group of the environment it's run in, and each of these takes
`--json`. Regrouping with `G` in `oo ui` sends no message.

#### Messages

**`oo send`** gives each session the message with who it's from, who else got it, and the
command that answers it. That wording, and how it gets there, is OOCP, the oo communication
protocol:

```
[oo message] From: fde-120, session oo-1 (Plan the epic). To: every agent in fde-121.

The export API is v2 now.

[To answer: oo send fde-120 -s oo-1 "…"   `oo guide` explains oo.]
```

A session back at its prompt has it typed there and sent, so it starts a turn on it. One in
the middle of a turn isn't typed at, since what's typed could land on a question it had
stopped to ask you. The message is left in the environment instead, under `~/.oo/mail`, and
the session's own hooks hand it to Claude after its next tool call, or as its turn ends:
within a step or two, without interrupting it. Several that are waiting are handed over
together, oldest first. Claude Code takes about 10,000 characters from a hook at a time, so
when more than that is waiting, the rest follow at the next tool call, and none is lost.
`oo send` says which happened for each session, and with `--json` prints it. The session that sends is never sent its own message.
A message can be 8,000 characters. A session that an oo from before any of this started
has no such hooks, so it's only reached at its prompt.

One sent from your machine, with `oo send` or from [`oo ui`](#messages-under-the-list),
says it's from you, and a session answers it with **`oo send --person "…"`**. That's how
a session tells you anything without your opening it. It goes nowhere: it's left in the
session's own environment, under `~/.oo/mail/person`, where the `oo ui` on your machine
finds it over the connection it keeps there. It shows among the messages as to "you", and
comes up as a notification if `oo ui` was open when it was sent. With `oo ui` closed, it's
there the next time you open it.

**`oo me`** prints the environment and session it's run in, which is what a session tells
another to answer it by. **`oo inbox`** prints the messages a session has had, and hands it
any that were waiting. You see every message as it's sent,
[under the list in `oo ui`](#messages-under-the-list).

Every session oo starts may run the commands that look and that pass messages without Claude
Code judging each one first: `oo guide`, `me`, `ls`, `sessions`, `said`, `inbox`, `send`,
`groups`, `group` and `name`.
Without that, a session asked something by another takes answering for something nobody
asked of it, and refuses. Creating, starting, stopping and deleting are judged like anything
else it does.

Every Claude Code oo starts may also run `git add`, `git commit` and `git push` without being
judged, whatever the branch and however it's pushed, a force push included. Committing and
pushing is how its work gets to you, and a session nobody has open can't be told to go ahead.

### Creating environments

`oo new` needs a project to create from and an environment class (a machine in a region) to run
on. Each defaults to whatever your newest environment used, so it usually does what you did last
time. To choose, use the options or set them in your shell profile:

| | Option | Variable | Takes |
| --- | --- | --- | --- |
| **Project** | `-p, --project` | `OO_PROJECT` | An ID or name from `ona project list` |
| **Class** | `-c, --class` | `OO_CLASS` | An ID from `ona environment list-classes`, or words that pick one out, like `frankfurt` or `tokyo m7i` |
| **Name** | `-n, --name` | | Up to 80 characters, with its group. oo finds it by this name, as it does by branch |
| **GitHub CLI logins** | `--gh-hosts` | `OO_GH_HOSTS` | Nothing as an option. On where you have logins to copy, unless you say `--no-gh-hosts` or set the variable to `0` |
| **Buildkite CLI token** | `--bk-token` | `OO_BK_TOKEN` | Nothing as an option. On where `bk` has a token to copy, unless you say `--no-bk-token` or set the variable to `0` |
| **pesterchum** | `--pesterchum` | `OO_PESTERCHUM` | Nothing as an option, `1` as a variable. Off unless you ask |
| **oo** | `--oo` | `OO_OO` | Nothing as an option, `1` as a variable. Off unless you ask, and ticked in `oo ui`'s form |
| **Trust the repo** | `--trust` | `OO_TRUST` | Nothing as an option, `1` as a variable. Off unless you ask, and ticked in `oo ui`'s form |
| **Group** | `-g, --group` | | A [group](#groups) of yours, by name. A new name makes the group |

| **Branch** | `-b, --branch` | | A branch on GitHub, or a new one to start, like `adam/fde-123` |
| **Start from** | `--on` | | With `-b` for a new branch: the branch on GitHub to start it from, in place of `main` |
| **Run** | `--run` | | What to start a Claude Code session there on, or `-` to read it from stdin |

Class words prefer the classes the project offers, the same choices as Ona's region picker.

Once Ona has started the environment, oo runs `git pull origin main` in its repo, so you start
from the latest `main`. It does this for every new environment, with nothing to turn on, and
says whether it worked and how long it took. If the pull fails, oo shows what went wrong and
carries on, so you still get connected. Anything else the repo needs after a pull, like
`just pp`, is yours to run once you're in.

With `-t none`, oo prints the new environment's ID once it's set up, and nothing else on
stdout, so a script can go on with it: `id=$(oo new -t none)`.

With `-b`, oo then switches to that branch. If GitHub has the branch, you get it, tracking
GitHub's. If not, oo starts a new branch of that name from the `main` it just pulled, and tells
you it did. The switch only happens once the pull has worked, so that a new branch starts from
the latest `main`. If the pull failed, oo leaves the environment on the project's default branch
and says so. After all that, oo connects to it.

With `--on` as well, a new branch starts from another branch in place of `main`: the one it's
stacked on, as GitHub has it, so that one has to be pushed. The new branch isn't set to follow
it, so nothing pushed from the new one lands on the one under it. If GitHub already has the
branch you asked for, you get that as it is, and oo says it wasn't started from the other.

With `--run`, `oo new` is one command for a new agent:

```sh
oo new -b adam/fde-123 --on adam/fde-122 --group "Exports epic" --run "the task…"
```

Once the environment is set up and on its branch, oo starts a Claude Code session there on
what you gave it, as `oo run` does, and leaves it running. `--run -` reads it from stdin.
Nobody is looking at that session, so `--run` turns on `--oo`, for it to say how it got on,
and `--trust`, for it not to stop first. It doesn't connect you unless you say with `-t`, and
prints the environment's ID as `-t none` does. If the environment didn't end up on its branch,
no session is started, since its work would go on the wrong one, and oo says so and fails.

To have [pesterchum](https://github.com/adamtrain/pesterchum) in each new environment, set
`OO_PESTERCHUM=1` in your shell profile. After the pull, whether or not it worked, `oo new` then
runs `uv tool install git+https://github.com/adamtrain/pesterchum` in the environment, from your
home folder there. `--pesterchum` does it for one environment, and `--no-pesterchum` skips it for
one. An environment without uv has that installed first, with uv's own installer. If the
install fails, oo shows what went wrong and connects anyway.

The first Claude Code session in a new environment stops to ask whether you trust the repo's
folder, and then which of the MCP servers the repo sets up to turn on. A session nobody has open
waits there. To answer both ahead for each new environment, set `OO_TRUST=1` in your shell
profile. `oo new` then writes your answers where Claude Code keeps them in the environment: the
folder as trusted in `~/.claude.json`, and every server in the repo's `.mcp.json` as turned on in
its `.claude/settings.local.json`, which git is told to ignore if it doesn't already. `--trust`
does it for one environment, and `--no-trust` skips it for one. The form in `oo ui` has it
ticked unless you untick it, and `OO_TRUST=0` has it start unticked. They're the same answers
you'd give in the session, and they let the repo's own Claude Code settings, hooks and MCP
servers run without asking, so leave it on for projects that are yours, and untick it for one
that isn't.

Before either, a Claude Code that has never run in the environment shows its first-run
screens: a theme to pick, a note on security to read, and signing in. Where your token for
Claude Code is in the environment, as `CLAUDE_CODE_OAUTH_TOKEN` among your Ona secrets, there's
no signing in left to do, so the same option notes Claude Code as having been through them and
a session starts at its prompt. Only whether the token is there is looked at. Without it the
screens are left, since they're how you get to sign in, and that's yours to do in the first
session there: `/login`, and `u` in `oo ui` copies the link it shows.

`gh` is signed in on each new environment as it is where `oo new` is run: oo copies your
`~/.config/gh/hosts.yml` to the same place in the environment before connecting, making the
folder if it isn't there. That goes for an `oo new` an agent runs inside an environment too, so
the environments agents make for each other are signed in as the first one was. `--no-gh-hosts`
skips it for one environment, and `OO_GH_HOSTS=0` in your shell profile skips it every time.
Where there's no such file there's nothing to copy, and oo says nothing of it unless you asked
with `--gh-hosts`. If the copy fails, oo says so and connects anyway. That file can hold your
GitHub tokens, so turn this off for environments you wouldn't trust with them. If `gh` keeps
your token in your system's keychain instead, the file has no token in it, and `gh` in the
environment will still ask you to log in. The form in `oo ui` has it ticked where you have
logins to copy, unless you untick it.

For environments you already have, `oo gh-hosts` does the same copy whenever you like, say after
logging in again on your machine. It replaces the environment's `hosts.yml` with yours:

```sh
oo gh-hosts                   # the only running environment, or pick from a list
oo gh-hosts login billing     # the ones you name, starting any that are stopped
oo gh-hosts --all             # every running one, leaving stopped ones stopped
```

If one copy fails, oo says which, carries on with the rest, and exits with an error at the end.

`bk`, the Buildkite CLI, works the same way: on unless you say `--no-bk-token` for one
environment or set `OO_BK_TOKEN=0` in your shell profile, and from inside an environment too.
It keeps its token in your system's keychain rather than a file, so oo asks `bk` where it's run
for the token, then has `bk` in the new environment sign in with it for the same organization.
Without `bk`, or with a `bk` that's signed out, there's nothing to copy, and oo says nothing of
it unless you asked with `--bk-token`. If the sign-in fails, say because `bk` isn't installed
in the environment, oo says so and connects anyway. Turn this off for environments you
wouldn't trust with the token.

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
| `OO_GH_HOSTS` | Set to `0` to stop `oo new` copying your GitHub CLI logins, `~/.config/gh/hosts.yml`, into each new environment |
| `OO_BK_TOKEN` | Set to `0` to stop `oo new` copying your Buildkite CLI token into each new environment |
| `OO_PESTERCHUM` | Set to `1` to have `oo new` install pesterchum in each new environment, with `uv tool install` |
| `OO_OO` | Set to `1` to have `oo new` install oo in each new environment, for [its sessions to reach the others](#sessions-that-work-together). Set to `0` to have the form in `oo ui` start with it unticked |
| `OO_ONA_TOKEN` | Your Ona personal access token, for oo to be you with wherever it runs, [an environment included](#sessions-that-work-together). It's handed to each `ona` oo runs, and never written down |
| `OO_TRUST` | Set to `1` to have `oo new` tell Claude Code in each new environment that you trust the repo and want its MCP servers on, and skip its first-run screens where your token signs it in, so its first session doesn't stop to ask. Set to `0` to have the form in `oo ui` start with it unticked |
| `OO_PROMPTS` | The folder your library is in, with `oo ui`'s settings, instead of `~/.local/share/oo` |
| `OO_CLAUDE_ARGS` | Arguments to add whenever oo runs Claude Code, like `--permission-mode acceptEdits`, in place of the auto mode it's otherwise in. `oo ui`'s settings can add more, and so can a prompt or swarm. |
| `OO_TICKET_URL` | Where your tickets live, with `{}` where the ticket goes, like `https://example.atlassian.net/browse/{}`, for opening them from `oo ui`, unless its settings say |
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
its review threads and the latest comments under it, with when each comment was made,
whether it's yours and whether you've reacted to it, its place in the merge queue, and whether GitHub is set to merge it itself. A pull request with more than a hundred
check runs is asked about again for the rest. An environment's details ask once more, for
the one pull request's checks by name and what was said in its review threads. With merged pull requests
to be [unstacked](#unstacking-what-has-merged), each repository is asked once more which
stacks yours are in, and a stack is changed with a `POST` to its `unstack` and then one to
the repository's `stacks`. What a bot
wrote is asked for once more, by each comment's ID, the first time it's seen, to be sorted.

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

`oo gh-hosts` and `oo new` set up SSH as `oo cp` does, then send
`hosts.yml` down a single `ssh` connection that makes `~/.config/gh` and writes the file so only
you can read it.

`oo bk-token` and `oo new` read your token, its organization and its expiry from
`bk auth token --json`, or from `bk auth token` and `bk auth status` where `bk` is from before
it took `--json`, as an environment's can be. The token goes down a single `ssh` connection's stdin to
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

What oo knows of a session, it keeps in the session: tmux options on it, which the listing
prints. `@oo_label` is its tab's name and `@oo_state` what it's doing, set by the hooks oo
passes Claude Code with `--settings`. `@oo_args` is the arguments it was started with, and
`@oo_session` the ID of the conversation in it, which a `SessionStart` hook reads from what
Claude Code hands it and sets again whenever the conversation changes, as `/clear` and
`/resume` change it. For a session with no `@oo_session`, the listing looks for
`~/.claude/sessions/<pid>.json`, where Claude Code notes the conversation of each `claude`
that's running. Claude Code doesn't document that file, so a new version could move it.

Shutting down makes one `ssh` connection to each running environment, which lists its
sessions a last time and then runs `tmux -L oo kill-server`, and after it
`ona environment stop`. What the listing said goes in `asleep.json`. Starting up runs
`ona environment start` for each environment in it, then one `ssh` connection that starts
each session again, detached, with `tmux new-session -d -s oo-1 claude --resume <id>`, the
arguments it had, and oo's message as the prompt if it was cut short. A conversation Claude
Code can't find ends its session at once, so oo lists the sessions a moment later, and
what isn't there didn't come back. An environment is taken out of `asleep.json` as it comes
back, and the file goes when the last one has.

What each environment's sessions were when oo last heard goes in `sessions.json`, with the
`lastStartedAt` Ona gave for the environment then. A running environment whose
`lastStartedAt` has changed has been stopped and started since, so the sessions kept for it
that it isn't running are started again the same way, with a shorter message as the prompt
of one that was cut short. A session that goes missing while `lastStartedAt` stays
the same is forgotten only after its environment has run without it for a minute, since a
session can go a moment before Ona says its environment is stopping.

The agents oo runs in the background are Claude Code too, run another way: one `claude -p` per turn over `ssh`,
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
├── groups.py    # moving the groups an older oo kept on this machine into names on Ona
├── projects.py  # choosing a project and environment class for `oo new`
├── ona.py       # runs the ona CLI
├── github.py    # asks GitHub about branches through gh
├── stacks.py    # takes what has merged out of GitHub's own stacks, keeping the rest stacked
├── buildkite.py # reads your Buildkite token through bk, and signs bk in on an environment
├── ssh.py       # copies files over ssh and scp, for `oo cp`, `oo new`, `oo gh-hosts` and `oo bk-token`
├── claude.py    # hands an environment to the Claude desktop app, for `oo claude`
├── tmux.py      # Claude Code sessions kept running in an environment, to come back to
├── transcript.py # what Claude last said in one, read from the conversation Claude Code keeps
├── report.py    # how things stand as JSON, for `oo ls --json` and its like
├── agents.py    # what sessions work together with: who one is, a message's wording, and `oo guide`
├── headless.py  # runs Claude Code in an environment a turn at a time, for what's in the background
├── attention.py # which environments want a look, and why
├── changes.py   # what an environment has changed since main, asked of git there
├── summary.py   # what those changes are for, written by Claude Code here
├── judge.py     # whether what a bot said on a pull request wants anything of you, likewise
├── gist.py      # what a long message between agents comes down to, likewise
├── prompts.py   # your library of prompts and swarms, and the blanks in them
├── store.py     # what `oo ui` keeps on this machine: your settings, and what it ran
├── pet.py       # the pet `oo ui` keeps when you say so: how it eats, grows and feels
├── render.py    # everything you see
└── tui/         # `oo ui`
    ├── app.py       # the list, its keys, and what keeps it up to date
    ├── ops.py       # what the keys do, reported rather than printed
    ├── new.py       # the form for a new environment
    ├── details.py   # one environment's details: its changes, sessions and agents
    ├── help.py      # the keys, on ?
    ├── oocp.py      # the messages agents send each other, under the list and in the log
    ├── pr.py        # a pull request, as a few words in the list and as its threads
    ├── threads.py   # its unresolved review threads, listed in the details
    ├── kept.py      # Claude Code itself in a tab
    ├── session.py   # an agent of oo's own in a tab
    ├── asking.py    # what an agent puts to you: may it use this tool, which of these
    ├── terminal.py  # SSH in a terminal over the list
    ├── library.py   # picking a prompt or swarm and filling it in
    ├── writing.py   # writing a prompt, or putting a swarm together
    ├── results.py   # what's been run in the background, and what came of it
    ├── pet.py       # your pet in the corner of the list, and close up
    ├── modals.py    # the small boxes: a question, the settings, a group, a name
    └── clipboard.py # copying a prompt
docs/
└── claude-desktop.md  # why `oo claude` needs its SSH workaround, and how to undo it
```

## License

[CC0 1.0](LICENSE). oo is dedicated to the public domain.

oo is an independent project and isn't affiliated with or endorsed by Ona.
