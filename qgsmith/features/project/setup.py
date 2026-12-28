"""Prepare an existing project for development with QGIS."""

from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from qgsmith.features.profile.probe import (
    QgisProfile,
    QgisProfileProbe,
    QgisProfiles,
)
from qgsmith.features.qgis.distribution import environment_distribution
from qgsmith.features.qgis.models import QgisCommand, QgisEnvironment
from qgsmith.features.qgis.selection import (
    QgisEnvironmentSelector,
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
        with step("Discovering QGIS runtimes"):
            report = self._discovery_service.discover_with_report()
        for failure in report.failures:
            log(f"::   probe failed: {failure}")
        environment = QgisEnvironmentSelector(report.environments).select(
            options.qgis,
            preferred=existing.preferred_command,
            choose=partial(
                options.select_environment, existing.preferred_command
            )
            if options.select_environment is not None
            else None,
        )
        distribution = environment_distribution(environment)
        log(f":: Selected QGIS {environment.version} ({distribution})")
        log(f"::   QGIS:   {environment.command.executable}")
        log(f"::   Python: {environment.python_command.executable}")
        with step(f"Reading QGIS {environment.version} profiles"):
            profiles = self._profile_probe.probe(environment)
        saved = existing.targets.get(distribution)
        name = options.profile
        if (
            name is None
            and saved
            and same_command(saved.command, environment.command)
        ):
            name = saved.profile
        if name is None and options.select_profile is not None:
            profile = options.select_profile(profiles)
        else:
            profile = self._select_profile(profiles, name)
        log(
            f":: Selected profile: {profile.name} "
            f"({profile.plugins_directory})"
        )
        target = QgisTarget(
            distribution=distribution,
            command=environment.command,
            profile=profile.name,
            profiles_root=profiles.root,
            profile_dir=profile.directory,
            plugins_dir=profile.plugins_directory,
        )
        if options.confirm_target is not None:
            options.confirm_target(target)
        updated_targets = dict(existing.targets)
        updated_targets[distribution] = target
        configuration = Configuration(
            targets=updated_targets,
            active=distribution,
        )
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
        self, profiles: QgisProfiles, profile_name: str | None
    ) -> QgisProfile:
        if profile_name is not None:
            return profiles.by_name(profile_name)
        for profile in profiles.profiles:
            if profile.name == "default":
                return profile
        available = ", ".join(p.name for p in profiles.profiles)
        raise InitError(
            f"No default QGIS profile found; pass --profile with one of: "
            f"{available}"
        )

    def _configure_vscode(self, environment: QgisEnvironment) -> None:
        VscodeConfigurator(self._project).update(
            QgisPythonEditorConfigurationFactory(self._project).create(
                environment
            )
        )
