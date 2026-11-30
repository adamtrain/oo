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
- **Knows what you mean.** `oo c`, `oo open` and `oo claude` with no branch use the one running
  environment, or let you pick from a list. Typos get a "did you mean".
- **A fresh environment in one command.** `oo new` creates an environment the way you did last
  time and connects you to it, or opens it in your editor or the Claude app.
- **Doesn't make you wait.** Starting, stopping and deleting return straight away while Ona
  carries on in the background.
- **Quiet.** ona's own output stays behind a spinner with a timer. If something goes wrong, you
  see ona's error and any fixes it suggests.
- **Just a wrapper.** Everything goes through the `ona` and `gh` CLIs you already have set up.
  oo has no config file of its own. The one exception is `oo claude`, which writes SSH host
  entries; see [docs/claude-desktop.md](docs/claude-desktop.md) for what it changes and how to
  undo it.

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
seconds and GitHub every 60. It's made to sit beside the Claude desktop app, not to replace any
of it. The app shows your sessions, and `oo ui` shows the environments they run in.

| Key | |
| --- | --- |
| `Enter` | SSH into the environment. oo steps aside, and comes back when you exit. |
| `c` | Open it in the Claude desktop app, as `oo claude` does |
| `o` | Open it in your editor, `$OO_EDITOR` if you set one |
| `p` | Open its pull request in your browser |
| `s` | Stop it if it's running, or start it if it's stopped |
| `d` | Delete it, once you've said yes. oo warns you first about work GitHub doesn't have. |
| `n` | Create an environment, from a form with `oo new`'s options set to what you used last |
| `l` | Open your [prompt library](#prompts) |
| `r` | Ask Ona and GitHub again right now |
| `q` | Quit |

Under the list is more about the environment the cursor is on. Under that is a log of what oo
has done, where most lines end with the command that does the same thing.

A `▲` marks an environment that wants a look, and the Attention column says why. A pane too
narrow for that column leaves it out, and the reason shows under the list instead.

| | |
| --- | --- |
| **idle 3h** | It's running, and nothing has happened in it for an hour or more |
| **merged** | Its pull request is merged, so it can probably go |
| **unsaved work** | It's stopped, with uncommitted files or a commit GitHub doesn't have |

While `oo ui` is open, it also keeps `bk` signed in on every running environment. It copies
your Buildkite CLI token to each one when it opens, to any that start running later, and to
all of them again as soon as the token expires and `bk` on your machine has renewed it. It
says so each time, and never asks. It carries on while you're in an SSH session you started
from the list, and tells you what it did when you come back. That's every running environment,
whether or not it had a token before, so set `OO_BK_TOKEN=0` if you'd rather it left them
alone. Without `bk` on your machine, it does nothing.

### Prompts

Your prompt library is a folder of `.md` and `.txt` files, one prompt in each, in folders of
their own if you like. It's `~/.local/share/oo` unless you set `OO_PROMPTS`. oo reads the
folder each time you press `l`, so a file you add or change is there the next time.

```markdown
---
title: Review a pull request
description: read the diff, then the tests
---
Review pull request {{pr}} on {{branch}}.

Focus on {{focus=correctness and missing tests}}.
```

The lines between the dashes are optional. Without a `title`, a prompt is called by its first
`# heading`, or else by its file name.

Write `{{name}}` wherever you'd fill something in each time, or `{{name=usual value}}` to start
it off. When you pick a prompt, oo asks for each blank and shows the prompt as it will read.
Blanks with these names start as what oo knows about the environment the cursor is on:

| | |
| --- | --- |
| `{{branch}}` | Its branch, like `adam/login-fix` |
| `{{repo}}` | Its repository's name |
| `{{env}}` | Its Ona name, or else its branch |
| `{{pr}}`, `{{pr_url}}` | Its pull request, like `#1234`, and the link to it |

Then choose where the prompt goes:

- **Type into Claude app** opens a new session on the environment in the Claude desktop app,
  with the prompt typed in. The app never sends a prompt from a link, so pressing Enter there
  is yours to do. A prompt over 12,000 characters is too long for a link, so oo puts it on
  your clipboard to paste.
- **Run in environment** has oo run Claude Code there itself, and shows you what it says and
  does. See below.
- **Copy** puts it on your clipboard.

### Claude Code, run by oo

**Run in environment** runs the Claude Code CLI in the environment's repo over SSH, with no
desktop app involved. oo shows each thing Claude says and each tool it uses as they happen,
and gives you a line to answer on when it's done. It needs `claude` installed and logged in
there.

Nobody is there for Claude Code to ask, so it turns down any tool its settings in the
environment don't already allow, and oo shows you what it turned down. To allow more, put the
arguments in `OO_CLAUDE_ARGS`, and oo adds them to every `claude` it runs:

```sh
export OO_CLAUDE_ARGS="--permission-mode acceptEdits"
```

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
| `OO_BK_TOKEN` | Set to `1` to have `oo new` copy your Buildkite CLI token into each new environment. Set to `0` to stop `oo ui` keeping `bk` signed in on running ones. |
| `OO_PESTERCHUM` | Set to `1` to have `oo new` install pesterchum in each new environment, with `uv tool install` |
| `OO_PROMPTS` | The folder your prompt library is in, instead of `~/.local/share/oo` |
| `OO_CLAUDE_ARGS` | Arguments to add when `oo ui` runs Claude Code in an environment, like `--permission-mode acceptEdits` |

## How it works

oo reads your environments with `ona environment list --format json`, then passes the matching
ID to `ona environment ssh`, `open`, `start`, `stop` or `delete`. It runs these with their output
hidden behind a spinner, and if one fails, it shows the `Error:` and "Possible resolutions" ona
printed. `oo c` and `oo open` start a stopped environment that way first, then replace themselves
with the ona process, so SSH gets your terminal to itself.

Pull requests and push status come from a single GitHub GraphQL query per repository, made
through `gh api`. It asks for each branch's newest pull request and whether each environment's
latest commit exists on GitHub. If `gh` isn't installed, oo skips that column. If the query
fails, oo says so and lists everything else.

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
the list stays usable while they finish. For SSH it hands the terminal to `ona environment ssh`
and takes it back when the session ends.

A prompt goes to the Claude desktop app as `q` in the same `claude://code/new` link `oo claude`
opens. To run Claude Code itself, oo runs one
`claude -p --output-format stream-json --verbose` per turn over `ssh`, through a login `bash`
so that `claude` is on the `PATH`. The prompt goes down stdin, never on a command line, and
each line of JSON that comes back is something Claude said or did. Later turns add
`--resume` with the session ID the first one reported.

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
├── headless.py  # runs Claude Code in an environment itself, a turn at a time
├── attention.py # which environments want a look, and why
├── prompts.py   # your prompt library, and the blanks in it
├── render.py    # everything you see
└── tui/         # `oo ui`
    ├── app.py       # the list, its keys, and what keeps it up to date
    ├── ops.py       # what the keys do, reported rather than printed
    ├── new.py       # the form for a new environment
    ├── library.py   # picking a prompt and filling it in
    ├── session.py   # a Claude Code session run by oo
    ├── modals.py    # the question before deleting
    └── clipboard.py # copying a prompt
docs/
└── claude-desktop.md  # why `oo claude` needs its SSH workaround, and how to undo it
```

## License

[CC0 1.0](LICENSE). oo is dedicated to the public domain.

oo is an independent project and isn't affiliated with or endorsed by Ona.
