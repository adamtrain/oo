"""Everything oo prints for people to read."""

from __future__ import annotations

from datetime import UTC, datetime

from rich.console import Console
from rich.table import Table
from rich.text import Text

from .envs import Env
from .github import BranchStatus
from .projects import EnvClass, Project

ACCENT = "#7c83f7"
ERROR = "#f2506e"
FAINT = "grey42"
GREEN = "#1fbf8f"
AMBER = "#eb9a12"
PURPLE = "#a871f7"
BLUE = "#3b9eff"
# Claude's own orange. It marks where what you type goes to Claude Code, and nothing else.
CLAUDE = "#d97757"
ON_CLAUDE = "#1a1a1a"  # what's written on it

PR_LOOKS = {
    "draft": FAINT,
    "open": GREEN,
    "approved": f"bold {GREEN}",
    "stale approval": AMBER,
    "changes requested": AMBER,
    "merged": PURPLE,
    "closed": ERROR,
}
PR_LABELS = {"changes requested": "changes req."}  # keeps the table inside 80 columns

PHASE_LOOKS = {
    "running": ("●", GREEN),
    "starting": ("◔", AMBER),
    "creating": ("◔", AMBER),
    "updating": ("◔", AMBER),
    "stopping": ("◕", AMBER),
    "stopped": ("○", FAINT),
    "deleting": ("✕", ERROR),
    "deleted": ("✕", FAINT),
}


def ago(when: datetime | None, now: datetime | None = None) -> str:
    if when is None:
        return "?"
    seconds = ((now or datetime.now(UTC)) - when).total_seconds()
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds // 60)}m ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)}h ago"
    if seconds < 60 * 86400:
        return f"{int(seconds // 86400)}d ago"
    return when.strftime("%b %-d, %Y")


def created(when: datetime | None) -> str:
    """Date and time in your timezone, precise enough to tell same-day environments apart."""
    return when.astimezone().strftime("%b %-d %H:%M") if when else "?"


def branch(env: Env, prefix: str) -> Text:
    """The branch with your prefix dimmed, so the part you'd type stands out."""
    if not env.branch:
        return Text(env.short_branch(prefix), style="bold")
    short = env.short_branch(prefix)
    if short == env.branch:
        return Text(short, style="bold")
    return Text.assemble((prefix, FAINT), (short, "bold"))


def phase(env: Env) -> Text:
    dot, color = PHASE_LOOKS.get(env.phase, ("?", FAINT))
    return Text.assemble((f"{dot} ", color), (env.phase, "" if env.running else color))


def pull_request(status: BranchStatus | None) -> Text:
    if status is None or status.pr is None:
        return Text()
    pr = status.pr
    # Blue while GitHub is to merge it itself or it's in the merge queue, which only the
    # full-screen list asks about.
    blue = BLUE if pr.merging else PURPLE if pr.state == "merged" else ""
    number_style = f"{blue} link {pr.url}".strip() if pr.url else blue
    return Text.assemble(
        (f"#{pr.number}", number_style),
        " ",
        (PR_LABELS.get(pr.state, pr.state), PR_LOOKS.get(pr.state, FAINT)),
    )


def changes(env: Env, status: BranchStatus | None) -> Text:
    parts = [f"{env.changed_count} uncommitted"] if env.changed_count else []
    if status and status.pushed is False:
        parts.append("unpushed")
    return Text(", ".join(parts), style=AMBER)


def env_cells(
    envs: list[Env],
    prefix: str,
    *,
    github: dict[str, BranchStatus] | None = None,
    names: bool = True,
) -> tuple[list[str], list[list[Text]]]:
    """The list's column headings, and each environment's cells under them.

    Environments on a branch get a Name column if any has a name and `names` allows it. When
    the shown names repeat, rows also show the end of their ID and when they were created, to
    tell them apart. Pass what GitHub said about each branch as `github` to get a PR column.
    """
    show_repo = len({e.repo for e in envs}) > 1
    # An environment without a branch already shows its name in the Branch column.
    show_name = names and any(e.branch and e.name for e in envs)
    twins = len({e.short_branch(prefix) for e in envs}) < len(envs)
    headings = [
        "Branch",
        *(["Name"] if show_name else []),
        *(["ID"] if twins else []),
        *(["Repo"] if show_repo else []),
        "Status",
        *(["Created"] if twins else []),
        "Active",
        *(["PR"] if github is not None else []),
        "Changes",
    ]
    rows: list[list[Text]] = []
    for env in envs:
        status = github.get(env.id) if github else None
        cells = [branch(env, prefix)]
        if show_name:
            cells.append(Text(env.name if env.branch else ""))
        if twins:
            cells.append(Text(env.short_id, style=ACCENT))
        if show_repo:
            cells.append(Text(env.repo))
        cells.append(phase(env))
        if twins:
            cells.append(Text(created(env.created)))
        cells.append(Text(ago(env.last_active), style=FAINT))
        if github is not None:
            cells.append(pull_request(status))
        cells.append(changes(env, status))
        rows.append(cells)
    return headings, rows


def env_table(
    envs: list[Env],
    prefix: str,
    *,
    width: int | None = None,
    numbered: bool = False,
    github: dict[str, BranchStatus] | None = None,
    names: bool = True,
) -> Table:
    """One row per environment, fitted to `width` by cutting the branch and name short if need be.

    The columns are `env_cells`'s, with the Name column left out if `width` has no room for it.
    """
    headings, rows = env_cells(envs, prefix, github=github, names=names)
    if numbered:
        headings = ["#", *headings]
        rows = [[Text(str(i)), *row] for i, row in enumerate(rows, 1)]
    table = Table(box=None, pad_edge=False, padding=(0, 1), header_style=FAINT)
    for heading in headings:
        if heading == "#":
            table.add_column("#", justify="right", style=FAINT, no_wrap=True)
        elif heading in ("Branch", "Name"):
            table.add_column(heading, no_wrap=True, overflow="ellipsis")
        else:
            table.add_column(heading, no_wrap=True)
    for cells in rows:
        table.add_row(*cells)

    if width is not None:
        # Every other column gets what it needs, plus a gap of 2 between columns.
        branch_index = headings.index("Branch")
        name_index = headings.index("Name") if "Name" in headings else None
        needs = [
            max(len(str(column.header)), *(row[i].cell_len for row in rows))
            for i, column in enumerate(table.columns)
        ]
        others = sum(n for i, n in enumerate(needs) if i not in (branch_index, name_index))
        room = width - others - 2 * (len(rows[0]) - 1)
        if name_index is not None:
            # The branch keeps at least 10 and the name at least 6, or the name goes. Past that, the
            # name grows to fit while the branch keeps 20, which shows most of a branch.
            if room < 10 + 6:
                return env_table(
                    envs, prefix, width=width, numbered=numbered, github=github, names=False
                )
            keep = min(needs[branch_index], 20)
            name_width = min(needs[name_index], max(6, room - keep))
            table.columns[name_index].max_width = name_width
            room -= name_width
        table.columns[branch_index].max_width = max(10, room)
    return table


def listing(
    console: Console, envs: list[Env], prefix: str, github: dict[str, BranchStatus] | None
) -> None:
    console.print()
    console.print(env_table(envs, prefix, width=console.width, github=github))
    console.print()


def heading(console: Console, verb: str, env: Env, prefix: str, note: str = "") -> None:
    """e.g. `→ Connecting to adam/login-fix · running`"""
    line = Text.assemble(("→ ", ACCENT), (f"{verb} ", ACCENT), branch(env, prefix))
    line.append(f" · {note or env.phase}", style=FAINT)
    console.print(line)


def question(console: Console, message: str) -> None:
    console.print(Text.assemble(("? ", f"bold {ACCENT}"), (message, "bold")))


def warning_line(message: str) -> Text:
    return Text.assemble(("! ", f"bold {AMBER}"), message)


def warning(console: Console, message: str, detail: str | None = None) -> None:
    console.print(warning_line(message))
    if detail:
        console.print(Text(f"  {detail}", style=FAINT))


def duration(seconds: float) -> str:
    seconds = round(seconds)
    return f"{seconds}s" if seconds < 60 else f"{seconds // 60}m {seconds % 60:02d}s"


def names(envs: list[Env]) -> str:
    """e.g. `adam/a`, `adam/a and adam/b`, `adam/a, adam/b and adam/c`"""
    named = [e.branch or e.name or e.id for e in envs]
    return named[0] if len(named) == 1 else ", ".join(named[:-1]) + f" and {named[-1]}"


def working(message: str, elapsed: float | None = None) -> Text:
    """Spinner text, with how long it's been going once that's worth saying."""
    text = Text(message, style=ACCENT)
    if elapsed and elapsed >= 1:
        text.append(f" · {duration(elapsed)}", style=FAINT)
    return text


def success_line(message: str, note: str = "") -> Text:
    line = Text.assemble(("✓ ", f"bold {GREEN}"), message)
    if note:
        line.append(f" {note}", style=FAINT)
    return line


def success(console: Console, message: str, note: str = "") -> None:
    console.print(success_line(message, note))


def error_line(message: str) -> Text:
    return Text.assemble(("✗ ", f"bold {ERROR}"), (message, "bold"))


def error(console: Console, message: str, *, detail: str | None = None, hint: str | None = None):
    console.print(error_line(message))
    if detail:
        console.print(Text(f"  {detail}", style=FAINT))
    if hint:
        console.print(Text.from_markup(f"  {hint}"))


def creating(console: Console, project: Project, env_class: EnvClass | None) -> None:
    """e.g. `→ Creating an environment from Web app · m7i.xlarge in Frankfurt`"""
    line = Text.assemble(
        ("→ Creating an environment from ", ACCENT), (project.name or project.id, "bold")
    )
    line.append(f" · {env_class}" if env_class else " · on Ona's default class", style=FAINT)
    console.print(line)
