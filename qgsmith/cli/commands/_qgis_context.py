# SPDX-License-Identifier: GPL-2.0-or-later

from pathlib import Path

import typer

from qgsmith.cli.runtime import Invocation, Output, invocation
from qgsmith.cli.selection import choose
from qgsmith.features.profile.probe import ProfileKind, QgisProfileProbe
from qgsmith.features.profile.resolver import ProfileCatalog, ProfileError
from qgsmith.features.project.configuration import (
    Configuration,
    ConfigurationCache,
    ConfigurationError,
    QgisTarget,
)
from qgsmith.features.project.context import ProjectNotFoundError
from qgsmith.features.qgis.distribution import environment_distribution
from qgsmith.features.qgis.models import QgisCommand, QgisEnvironment
from qgsmith.features.qgis.probe import QgisProbeError
from qgsmith.features.qgis.selection import (
    QgisEnvironmentSelector,
    QgisSelectorInputError,
    is_flatpak_selector,
    same_command,
)
from qgsmith.features.qgis.service import QgisDiscoveryService


class LaunchContext:
    """Resolve one-off launch options against the project and installation."""

    def __init__(self, ctx: typer.Context, *, require_project: bool = False):
        self.output: Output = ctx.obj
        self.invocation: Invocation = invocation(ctx)
        self.cache: ConfigurationCache | None = None
        self.project_root: Path | None = None
        self.label = "this invocation"
        try:
            project = self.invocation.project()
        except ProjectNotFoundError:
            if require_project:
                raise typer.BadParameter(
                    "Run inside a plugin project or select it with --project",
                    param_hint="--project",
                ) from None
        else:
            self.project_root = project.root
            self.label = project.name
            self.cache = ConfigurationCache(project.root)
        self.configuration = (
            self.cache.read_or_default() if self.cache else Configuration()
        )

    def environment(
        self,
        selector: str | None,
        *,
        no_input: bool,
        param: str = "--qgis",
        change: bool = False,
        service: QgisDiscoveryService | None = None,
    ) -> QgisEnvironment:
        if service is None:
            service = QgisDiscoveryService.for_current_platform()
        saved = self.configuration.preferred_command
        selector = self.invocation.qgis_selector(selector)
        if selector and (self.invocation.cwd / selector).is_file():
            selector = str(self.invocation.cwd / selector)
        command = None
        if selector and Path(selector).is_absolute():
            command = QgisCommand(Path(selector))
            if not command.executable.is_file():
                raise typer.BadParameter(
                    f"QGIS executable not found: {command.executable}",
                    param_hint=param,
                )
        elif selector is None and not change:
            command = saved
        try:
            with self.output.progress("Checking QGIS runtimes"):
                if command is not None:
                    return service.probe_command(command)
                if selector is not None and is_flatpak_selector(selector):
                    return service.probe_flatpak(selector)
                report = service.discover_with_report()
            for failure in report.failures:
                self.output.detail(f"Probe failed: {failure}")
            return QgisEnvironmentSelector(report.environments).select(
                selector,
                selector_hint=param,
                choose=(
                    self._choose_installation
                    if self.output.can_prompt(no_input)
                    else None
                ),
            )
        except QgisSelectorInputError as error:
            raise typer.BadParameter(str(error), param_hint=param) from None
        except QgisProbeError as error:
            if command is not None and command is saved:
                raise QgisProbeError(
                    f"{error}. Select another installation with {param} "
                    "or run `qgsmith qgis use`"
                ) from error
            raise

    def profile(
        self,
        environment: QgisEnvironment,
        name: str | None,
        *,
        user: bool,
        isolated: bool,
    ) -> Path:
        if user and isolated:
            raise typer.BadParameter("Specify either --user or --isolated")
        kind = (
            ProfileKind.ISOLATED
            if isolated
            else ProfileKind.USER
            if user
            else None
        )
        if isolated and self.project_root is None:
            raise typer.BadParameter(
                "Select a plugin project to use an isolated profile",
                param_hint="--isolated",
            )
        try:
            if name is not None:
                ProfileCatalog.validate_name(name)
            saved = self.saved_target(environment)
            preferred = saved.selected_profile if saved else None
            scope = kind
            if preferred and name is None:
                scope = scope or preferred.kind
            catalog = self.profile_catalog(environment, scope)
            return catalog.resolve(name, kind, saved=preferred).directory
        except (ProfileError, ValueError) as error:
            if name is not None:
                raise typer.BadParameter(
                    str(error), param_hint="--profile"
                ) from None
            raise ProfileError(
                f"{error}. Select an existing profile with --profile"
            ) from error

    def saved_target(
        self, environment: QgisEnvironment | None = None
    ) -> QgisTarget | None:
        """Return a saved profile only for its own installation."""
        if environment is None:
            try:
                return self.configuration.active_target
            except ConfigurationError:
                return None
        saved = self.configuration.targets.get(
            environment_distribution(environment)
        )
        if saved and same_command(saved.command, environment.command):
            return saved
        return None

    def profile_catalog(
        self,
        environment: QgisEnvironment | None,
        kind: ProfileKind | None,
        *,
        use_saved_root: bool = True,
    ) -> ProfileCatalog:
        """Read the runtime's user root and the project's local root."""
        if kind is ProfileKind.ISOLATED or environment is None:
            return ProfileCatalog(project_root=self.project_root)
        saved = self.saved_target(environment)
        if (
            use_saved_root
            and saved
            and saved.selected_profile.kind is ProfileKind.USER
            and self.project_root
        ):
            return saved.profile_catalog(self.project_root)
        with self.output.progress("Reading QGIS user profiles"):
            profiles = QgisProfileProbe().probe(environment)
        return ProfileCatalog(
            profiles.root, self.project_root, profiles.profiles
        )

    def _choose_installation(
        self, environments: tuple[QgisEnvironment, ...]
    ) -> QgisEnvironment:
        saved = self.configuration.preferred_command
        current = next(
            (
                index
                for index, item in enumerate(environments)
                if saved is not None and same_command(item.command, saved)
            ),
            None,
        )
        labels = [
            f"{item.version}  {' '.join(item.command.invocation())}"
            for item in environments
        ]
        index = choose(
            self.output,
            f"Select a QGIS installation for {self.label}",
            labels,
            current=current,
            default=current,
        )
        return environments[index]
