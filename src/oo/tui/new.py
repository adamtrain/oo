"""The form for a new environment: `oo new`'s options, filled in with what you did last time."""

from __future__ import annotations

import contextlib
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import ClassVar

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Input, Label, Select, Static

from .. import ona
from ..cli import GH_HOSTS_VAR, MAX_NAME, OO_VAR, PESTERCHUM_VAR, TRUST_VAR, safe_branch
from ..envs import Env, branch_prefix
from ..ona import OnaError
from ..projects import (
    CLASS_VAR,
    PROJECT_VAR,
    ChoiceError,
    EnvClass,
    Project,
    pick_class,
    pick_project,
)
from . import ops


class NewScreen(ModalScreen[ops.NewRequest | None]):
    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "cancel", "Cancel")]
    # The project and class are usually right already, so start where there's something to type.
    AUTO_FOCUS = "#name"

    def __init__(self, groups: list[str] | None = None, group: str | None = None) -> None:
        super().__init__()
        self.groups = groups or []  # the groups of yours it could go in
        # The one it starts on: where the cursor was when you asked for it.
        self.group = group if group in self.groups else None
        self.envs: list[Env] = []
        self.env_classes: list[EnvClass] = []
        self.projects: dict[str, Project] = {}

    def compose(self) -> ComposeResult:
        prefix = branch_prefix()
        with VerticalScroll(classes="box form", can_focus=False):
            yield Label("New environment", classes="title")
            with Horizontal(classes="row"):
                yield Label("Project", classes="name")
                yield Select[str]([], id="project", prompt="Asking Ona…", compact=True)
            with Horizontal(classes="row"):
                yield Label("Class", classes="name")
                yield Select[str]([], id="class", prompt="Ona's choice", compact=True)
            with Horizontal(classes="row"):
                yield Label("Name", classes="name")
                yield Input(
                    id="name",
                    placeholder="optional, like login-fix",
                    max_length=MAX_NAME,
                    compact=True,
                )
            with Horizontal(classes="row"):
                yield Label("Branch", classes="name")
                yield Input(
                    id="branch",
                    placeholder=f"optional: one on GitHub, or a new one like {prefix}fde-123",
                    compact=True,
                )
            if self.groups:  # with none to choose from, there's nothing to ask
                with Horizontal(classes="row"):
                    yield Label("Group", classes="name")
                    yield Select[str](
                        [("No group", ""), *((Text(name), name) for name in self.groups)],
                        value=self.group or "",
                        allow_blank=False,
                        id="group",
                        compact=True,
                    )
            yield Checkbox(
                "Copy my GitHub CLI logins into it",
                # On unless you've said otherwise, where there are any to copy.
                value=ops.flag_set(GH_HOSTS_VAR)
                or (not ops.flag_unset(GH_HOSTS_VAR) and ops.has_gh_hosts()),
                id="gh-hosts",
                compact=True,
            )
            yield Checkbox(
                "Install pesterchum in it",
                value=ops.flag_set(PESTERCHUM_VAR),
                id="pesterchum",
                compact=True,
            )
            yield Checkbox(
                "Install oo in it, for its sessions to reach the others",
                # On unless you've said otherwise, as a session can't ask for it later.
                value=not ops.flag_unset(OO_VAR),
                id="oo",
                compact=True,
            )
            yield Checkbox(
                "Have Claude Code trust the repo in it",
                # On unless you've said otherwise, as a session nobody has open waits to be asked.
                value=not ops.flag_unset(TRUST_VAR),
                id="trust",
                compact=True,
            )
            yield Static("", id="problem")
            with Horizontal(classes="buttons"):
                yield Button("Create", variant="primary", id="create")
                yield Button("Cancel", id="cancel")

    def on_mount(self) -> None:
        threading.Thread(target=self._ask, daemon=True).start()

    def _ask(self) -> None:
        """Ask Ona what there is to choose from. Runs off to one side."""
        try:
            with ThreadPoolExecutor() as pool:
                asked = pool.submit(ona.list_envs), pool.submit(ona.list_projects)
                classes = ona.list_classes()
                envs, projects = asked[0].result(), asked[1].result()
        except OnaError as e:
            self._on_ui(self._say, " ".join(part for part in ops.problem(e) if part))
            return
        self._on_ui(self._offer, envs, projects, classes)

    def _on_ui(self, callback, *args) -> None:
        # It fails once the form, or oo, has gone.
        with contextlib.suppress(Exception):
            self.app.call_from_thread(callback, *args)

    def _say(self, problem: str) -> None:
        if self.is_attached:
            self.query_one("#problem", Static).update(problem)

    def _offer(self, envs: list[Env], projects: list[Project], classes: list[EnvClass]) -> None:
        """Fill in the choices, set to what `oo new` would have picked by itself."""
        if not self.is_attached:
            return
        self.envs, self.env_classes = envs, classes
        self.projects = {p.id: p for p in projects}
        select = self.query_one("#project", Select)
        select.prompt = "Choose a project"
        select.set_options([(p.name or p.id, p.id) for p in projects])
        try:
            usual = pick_project(projects, envs, os.environ.get(PROJECT_VAR) or None)
        except ChoiceError:
            usual = None
        if usual and usual.id in self.projects:
            select.value = usual.id
        elif len(projects) == 1:
            select.value = projects[0].id

    @on(Select.Changed, "#project")
    def _offer_classes(self, event: Select.Changed) -> None:
        """Offer the classes the chosen project runs on, set to the one you used last."""
        project = self.projects.get(str(event.value))
        select = self.query_one("#class", Select)
        if project is None:
            select.set_options([])
            return
        by_id = {c.id: c for c in self.env_classes}
        offered = [by_id[i] for i in project.class_ids if i in by_id] or list(self.env_classes)
        try:
            wanted = os.environ.get(CLASS_VAR) or None
            usual = pick_class(self.env_classes, project, self.envs, wanted)
        except ChoiceError:
            usual = None
        if usual and usual not in offered:
            offered.append(usual)
        select.set_options([(str(c), c.id) for c in offered])
        if usual:
            select.value = usual.id

    @on(Button.Pressed, "#create")
    @on(Input.Submitted)
    def _create(self) -> None:
        chosen = self.query_one("#project", Select)
        project = None if chosen.is_blank() else self.projects.get(str(chosen.value))
        if project is None:
            self._say("Choose a project to create it from.")
            return
        branch = self.query_one("#branch", Input).value.strip()
        if branch and not safe_branch(branch):
            self._say("Give a branch without spaces that doesn't start with a hyphen.")
            return
        where = self.query_one("#class", Select)
        classes = {c.id: c for c in self.env_classes}
        self.dismiss(
            ops.NewRequest(
                project=project,
                env_class=None if where.is_blank() else classes.get(str(where.value)),
                name=self.query_one("#name", Input).value.strip(),
                branch=branch,
                gh_hosts=self.query_one("#gh-hosts", Checkbox).value,
                pesterchum=self.query_one("#pesterchum", Checkbox).value,
                oo=self.query_one("#oo", Checkbox).value,
                trust=self.query_one("#trust", Checkbox).value,
                group=next((str(s.value) for s in self.query("#group").results(Select)), ""),
            )
        )

    @on(Button.Pressed, "#cancel")
    def action_cancel(self) -> None:
        self.dismiss(None)
