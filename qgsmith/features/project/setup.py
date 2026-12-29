# SPDX-License-Identifier: GPL-2.0-or-later

"""Prepare an existing project for development with QGIS."""

from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from qgsmith.features.profile.probe import (
    ProfileKind,
    QgisProfile,
    QgisProfileProbe,
    QgisProfiles,
)
from qgsmith.features.profile.resolver import ProfileCatalog
from qgsmith.features.qgis.distribution import environment_distribution
from qgsmith.features.qgis.models import QgisCommand, QgisEnvironment
from qgsmith.features.qgis.selection import (
    QgisEnvironmentSelector,
    QgisSelectorInputError,
    same_command,
)
from qgsmith.features.qgis.service import QgisDiscoveryService
from qgsmith.features.tools.editor import (
    QgisPythonEditorConfigurationFactory,
)
from qgsmith.features.tools.vscode import VscodeConfigurator

from .configuration import (
    Configuration,
    ConfigurationCache,
    QgisTarget,
)
from .context import ProjectContext


class InitError(RuntimeError):
    """Raised when the project cannot be initialized."""


class EditorSetupError(InitError):
    """The QGIS selection was saved, but VS Code setup did not finish."""

    def __init__(
        self, path: Path, configuration: Configuration, error: Exception
    ):
        super().__init__(str(error))
        self.path = path
        self.configuration = configuration


@dataclass(frozen=True)
class InitOptions:
    """Inputs that control how the project is prepared."""

    qgis: str | None = None
    profile: str | None = None
    no_vscode: bool = False
    confirm_target: Callable[[QgisTarget], None] | None = None
    select_environment: (
        Callable[
            [QgisCommand | None, tuple[QgisEnvironment, ...]], QgisEnvironment
        ]
        | None
    ) = None
    select_profile: Callable[[QgisProfiles], QgisProfile] | None = None
    profile_kind: ProfileKind | None = None


class ProjectConfigurator:
    """Prepare a project: select QGIS, profile and VS Code settings."""

    def __init__(
        self,
        project: ProjectContext,
        profile_probe: QgisProfileProbe | None = None,
        configuration_cache: ConfigurationCache | None = None,
        discovery_service: QgisDiscoveryService | None = None,
    ):
        self._project = project
        self._profile_probe = profile_probe or QgisProfileProbe()
        self._configuration = configuration_cache or ConfigurationCache(
            project.root
        )
        self._discovery_service = (
            discovery_service or QgisDiscoveryService.for_current_platform()
        )

    def initialize(
        self,
        options: InitOptions,
        progress: Callable[[str], None] | None = None,
        *,
        stage: Callable[[str], AbstractContextManager] | None = None,
    ) -> Configuration:
        """Finish each reported stage before requesting caller input."""
        log = progress or (lambda _: None)
        step = stage or (lambda _: nullcontext())
        existing = self._configuration.read_or_default()
        if options.qgis is None and existing.installation is not None:
            with step("Checking selected QGIS runtime"):
                environment = self._discovery_service.probe_command(
                    existing.installation
                )
        else:
            environment = self._select_environment(
                options, existing, step, log
            )
        return self._configure(environment, existing, options, step, log)

    def _select_environment(
        self,
        options: InitOptions,
        existing: Configuration,
        step: Callable[[str], AbstractContextManager],
        log: Callable[[str], None],
    ) -> QgisEnvironment:
        with step("Discovering QGIS runtimes"):
            report = self._discovery_service.discover_with_report()
        for failure in report.failures:
            log(f"::   probe failed: {failure}")
        try:
            return QgisEnvironmentSelector(report.environments).select(
                options.qgis,
                preferred=existing.preferred_command,
                choose=partial(
                    options.select_environment, existing.preferred_command
                )
                if options.select_environment is not None
                else None,
            )
        except QgisSelectorInputError:
            path = Path(options.qgis) if options.qgis else None
            if (
                path is None
                or not path.is_absolute()
                or not path.is_file()
                or any(
                    env.command.executable.resolve() == path.resolve()
                    for env in report.environments
                )
            ):
                raise
            with step("Checking selected QGIS runtime"):
                return self._discovery_service.probe_command(QgisCommand(path))

    def _configure(
        self,
        environment: QgisEnvironment,
        existing: Configuration,
        options: InitOptions,
        step: Callable[[str], AbstractContextManager],
        log: Callable[[str], None],
    ) -> Configuration:
        distribution = environment_distribution(environment)
        log(f":: Selected QGIS {environment.version} ({distribution})")
        log(f"::   QGIS:   {environment.command.executable}")
        log(f"::   Python: {environment.python_command.executable}")
        saved = existing.targets.get(distribution)
        if saved and not same_command(saved.command, environment.command):
            saved = None
        kind = options.profile_kind
        if saved and options.profile is None:
            kind = kind or saved.selected_profile.kind
        with step(f"Reading QGIS {environment.version} profiles"):
            user_profiles = (
                self._profile_probe.probe(environment)
                if kind is not ProfileKind.ISOLATED
                else None
            )
            catalog = ProfileCatalog(
                user_root=user_profiles.root if user_profiles else None,
                project_root=self._project.root,
                user_profiles=user_profiles.profiles
                if user_profiles
                else None,
            )
        profile = self._select_profile(catalog, options, kind, saved)
        log(
            f":: Selected profile: {profile.name} "
            f"({profile.plugins_directory})"
        )
        target = QgisTarget(
            distribution=distribution,
            command=environment.command,
            profile=profile.name,
            profiles_root=catalog.root(profile.kind),
            profile_dir=profile.directory,
            plugins_dir=profile.plugins_directory,
            profile_kind=profile.kind,
        )
        if options.confirm_target is not None:
            options.confirm_target(target)
        if self._configuration.read_or_default() != existing:
            raise InitError(
                "Project selection changed during setup; try again"
            )
        configuration = existing.with_target(target)
        self._configuration.write(configuration)
        if not options.no_vscode:
            try:
                with step("Configuring VS Code"):
                    self._configure_vscode(environment)
            except (OSError, ValueError) as error:
                raise EditorSetupError(
                    self._configuration.path, configuration, error
                ) from error
        return configuration

    def _select_profile(
        self,
        catalog: ProfileCatalog,
        options: InitOptions,
        kind: ProfileKind | None,
        saved: QgisTarget | None,
    ) -> QgisProfile:
        scope = kind or ProfileKind.USER
        saved_profile = saved.selected_profile if saved else None
        if (
            options.profile is None
            and (saved_profile is None or saved_profile.kind is not kind)
            and options.select_profile is not None
        ):
            profiles = QgisProfiles(catalog.root(scope), catalog.list(scope))
            profile = options.select_profile(profiles)
            if profile not in profiles.profiles:
                raise InitError("Choose one of the listed QGIS profiles")
            return catalog.resolve(profile.name, profile.kind)
        return catalog.resolve(options.profile, kind, saved=saved_profile)

    def _configure_vscode(self, environment: QgisEnvironment) -> None:
        VscodeConfigurator(self._project).configure(
            QgisPythonEditorConfigurationFactory(self._project), environment
        )
