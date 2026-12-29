# SPDX-License-Identifier: GPL-2.0-or-later

from typing import Annotated

import typer

from qgsmith.cli.commands._qgis_context import LaunchContext
from qgsmith.cli.runtime import (
    Color,
    ColorOption,
    Json,
    LogFile,
    LogLevel,
    OperationError,
    Output,
    PartialFailure,
    Quiet,
    Verbose,
    message,
)
from qgsmith.cli.tables import Column
from qgsmith.features.profile.probe import (
    ProfileKind,
    QgisProfile,
)
from qgsmith.features.profile.resolver import (
    ProfileCatalog,
    ProfileDeletionError,
    ProfileError,
)
from qgsmith.features.project.configuration import (
    ConfigurationError,
    QgisTarget,
)
from qgsmith.features.qgis.distribution import environment_distribution
from qgsmith.features.qgis.models import QgisEnvironment
from qgsmith.features.qgis.processes import ProcessError, list_processes
from qgsmith.features.qgis.selection import (
    QgisSelectionError,
    QgisSelectorInputError,
)

User = Annotated[bool, typer.Option("--user", help="Use QGIS user profiles.")]
Isolated = Annotated[
    bool, typer.Option("--isolated", help="Use project-local profiles.")
]
QgisSelector = Annotated[
    str | None,
    typer.Option(
        "--qgis", help="QGIS launcher path, version or distribution."
    ),
]
NoInput = Annotated[
    bool, typer.Option("--no-input", help="Do not request interactive input.")
]
Name = Annotated[str, typer.Argument(help="Name of a QGIS profile.")]


def profile_kind(user: bool, isolated: bool) -> ProfileKind | None:
    """Convert mutually exclusive CLI scope flags to a profile kind."""
    if user and isolated:
        raise typer.BadParameter("Choose either --user or --isolated")
    if user:
        return ProfileKind.USER
    return ProfileKind.ISOLATED if isolated else None


def list_profiles(
    ctx: typer.Context,
    user: User = False,
    isolated: Isolated = False,
    qgis: QgisSelector = None,
    no_input: NoInput = False,
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """List QGIS user profiles and profiles in the selected project."""
    kind = profile_kind(user, isolated)
    context = _ProfileContext(ctx, kind)
    try:
        catalog = context.catalog(kind, qgis, no_input)
    except QgisSelectionError as error:
        if (
            qgis is not None
            or kind is not None
            or isinstance(error, QgisSelectorInputError)
        ):
            raise
        ctx.obj.warning(
            "No usable QGIS runtime; user profiles are unavailable."
        )
        catalog = ProfileCatalog(project_root=context.project_root)
    profiles = catalog.list(kind)
    roots = [
        str(root)
        for root in (
            catalog.user_root if kind is not ProfileKind.ISOLATED else None,
            catalog.root(ProfileKind.ISOLATED)
            if catalog.project_root and kind is not ProfileKind.USER
            else None,
        )
        if root is not None
    ]
    location = f" in {', '.join(roots)}" if roots else ""
    ctx.obj.table(
        [_profile_data(profile) for profile in profiles],
        (Column("Name"), Column("Type"), Column("Path")),
        [(p.name, p.kind.value, str(p.directory)) for p in profiles],
        empty=f"No QGIS profiles found{location}.",
    )


def create_profile(
    ctx: typer.Context,
    name: Name,
    user: User = False,
    isolated: Isolated = False,
    qgis: QgisSelector = None,
    no_input: NoInput = False,
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Create a profile directory (user scope by default)."""
    kind = profile_kind(user, isolated) or ProfileKind.USER
    _validate_name(name)
    context = _ProfileContext(ctx, kind)
    profile = context.catalog(kind, qgis, no_input).create(name, kind)
    _show_profile(ctx.obj, profile, "Created")


def info_profile(
    ctx: typer.Context,
    name: Annotated[
        str | None,
        typer.Argument(help="Profile name (default: saved profile)."),
    ] = None,
    user: User = False,
    isolated: Isolated = False,
    qgis: QgisSelector = None,
    no_input: NoInput = False,
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Show a profile's type and path. Without a saved choice, use default."""
    kind = profile_kind(user, isolated)
    _validate_name(name)
    context = _ProfileContext(ctx, kind)
    catalog = context.catalog(kind, qgis, no_input, name=name, use_saved=True)
    profile = catalog.resolve(name, kind, saved=context.saved_profile)
    ctx.obj.result(
        _profile_data(profile),
        f"{profile.name}\n  Type: {profile.kind.value}\n"
        f"  Path: {profile.directory}",
    )


def use_profile(
    ctx: typer.Context,
    name: Name,
    user: User = False,
    isolated: Isolated = False,
    qgis: QgisSelector = None,
    no_input: NoInput = False,
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Save an existing profile as the selected project's QGIS target."""
    kind = profile_kind(user, isolated)
    _validate_name(name)
    context = _ProfileContext(ctx, kind, require_project=True)
    catalog = context.catalog(
        kind, qgis, no_input, name=name, use_saved=True, for_use=True
    )
    profile = catalog.resolve(name, kind, saved=context.saved_profile)
    context.save(profile)
    _show_profile(ctx.obj, profile, "Selected")


def remove_profile(
    ctx: typer.Context,
    name: Name,
    user: User = False,
    isolated: Isolated = False,
    qgis: QgisSelector = None,
    no_input: NoInput = False,
    yes: Annotated[
        bool, typer.Option("--yes", "-y", help="Confirm permanent removal.")
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Preview removal without writing."),
    ] = False,
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Permanently remove one profile and its settings and plugins."""
    kind = profile_kind(user, isolated)
    _validate_name(name)
    context = _ProfileContext(ctx, kind)
    catalog = context.catalog(kind, qgis, no_input)
    profile = catalog.resolve(name, kind)
    plan = catalog.plan_removal(profile)
    output: Output = ctx.obj
    data = _profile_data(profile)
    location = f"{profile.name} ({profile.kind.value}) at {profile.directory}"
    consequence = "This permanently removes its settings, plugins and data."
    if dry_run:
        output.result(
            {**data, "removed": False},
            f"Would remove {location}. {consequence}",
        )
        return
    context.check_removal(profile)
    if not yes and not output.can_prompt(no_input):
        raise typer.BadParameter(
            "Pass --yes to confirm removal without input, or use --dry-run"
        )
    if not output.json and yes:
        typer.echo(f"Remove {location}. {consequence}", err=True)
    if not yes and not typer.confirm(
        f"Delete {location}? {consequence}", default=False, err=True
    ):
        raise OperationError("Removal cancelled. No profile removed.")
    context.check_removal(profile)
    try:
        plan.apply()
    except ProfileDeletionError as error:
        raise PartialFailure(
            f"Could not finish removing {location}: {message(error)}. "
            "Inspect the profile directory before retrying.",
            data={**data, "removed": False, "remainingPath": str(error.path)},
            text=f"Removal may be incomplete: {error.path}",
        ) from error
    output.success({**data, "removed": True}, "Removed", location)


class _ProfileContext(LaunchContext):
    def __init__(
        self,
        ctx: typer.Context,
        kind: ProfileKind | None,
        *,
        require_project: bool = False,
    ) -> None:
        super().__init__(
            ctx,
            require_project=require_project or kind is ProfileKind.ISOLATED,
        )
        self._environment: QgisEnvironment | None = None
        self._saved: QgisTarget | None = None

    @property
    def saved_profile(self) -> QgisProfile | None:
        return self._saved.selected_profile if self._saved else None

    def catalog(
        self,
        kind: ProfileKind | None,
        qgis: str | None,
        no_input: bool,
        *,
        name: str | None = None,
        use_saved: bool = False,
        for_use: bool = False,
    ) -> ProfileCatalog:
        self._saved = self.saved_target()
        if for_use:
            environment = self.environment(qgis, no_input=no_input)
            self._saved = self.saved_target(environment)
        else:
            environment = None
        needs_user = kind is not ProfileKind.ISOLATED and not (
            use_saved
            and kind is None
            and qgis is None
            and self._saved is not None
            and self._saved.selected_profile.kind is ProfileKind.ISOLATED
            and name is None
        )
        if environment is None and (needs_user or qgis is not None):
            environment = self.environment(qgis, no_input=no_input)
            self._saved = self.saved_target(environment)
        self._environment = environment
        scope = kind if needs_user else ProfileKind.ISOLATED
        return self.profile_catalog(environment, scope, use_saved_root=False)

    def save(self, profile: QgisProfile) -> None:
        if self.cache is None or self._environment is None:
            raise ProfileError("A project and QGIS runtime are required")
        target = QgisTarget.for_profile(
            environment_distribution(self._environment),
            self._environment.command,
            profile,
        )
        if self.cache.read_or_default() != self.configuration:
            raise ConfigurationError(
                "Project selection changed during profile selection; try again"
            )
        self.cache.write(self.configuration.with_target(target))

    def check_removal(self, profile: QgisProfile) -> None:
        configuration = self.cache.read_or_default() if self.cache else None
        if configuration and any(
            target.profile_dir.resolve() == profile.directory.resolve()
            for target in configuration.targets.values()
        ):
            raise ProfileError(
                f"Profile is selected by this project: {profile.directory}. "
                "Select another profile with `qgsmith profile use` first."
            )

        try:
            processes = list_processes()
        except ProcessError as error:
            raise ProfileError(
                f"Cannot verify that the profile is closed: {error}"
            ) from error
        for process in processes:
            if (
                process.profile is None
                or process.profile.casefold() == profile.name.casefold()
            ):
                raise ProfileError(
                    f"QGIS PID {process.pid} may be using "
                    f"{profile.directory}. "
                    "Close that QGIS instance before removing the profile."
                )


def _validate_name(name: str | None) -> None:
    if name is None:
        return
    try:
        ProfileCatalog.validate_name(name)
    except ValueError as error:
        raise typer.BadParameter(str(error), param_hint="NAME") from None


def _profile_data(profile: QgisProfile) -> dict[str, str]:
    return {
        "name": profile.name,
        "type": profile.kind.value,
        "path": str(profile.directory),
    }


def _show_profile(output: Output, profile: QgisProfile, label: str) -> None:
    output.success(
        _profile_data(profile),
        label,
        f"{profile.name} ({profile.kind.value}) at {profile.directory}",
    )
