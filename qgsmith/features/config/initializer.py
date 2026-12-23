"""Prepare an existing project for development: QGIS, profile, venv, VS Code."""

from collections.abc import Callable
import subprocess
from dataclasses import dataclass
from pathlib import Path

from qgsmith.features.config.editor import (
    QgisPythonEditorConfigurationFactory,
)
from qgsmith.features.config.vscode import VscodeConfigurator
from qgsmith.features.config.configuration import (
    Configuration,
    ConfigurationCache,
    QgisTarget,
)
from qgsmith.features.qgis.discovery.providers import (
    QgisDiscoveryProviderFactory,
)
from qgsmith.features.qgis.models import QgisEnvironment
from qgsmith.features.qgis.probe import QgisProbe
from qgsmith.features.qgis.profiles import (
    QgisProfile,
    QgisProfileProbe,
    QgisProfiles,
)
from qgsmith.features.qgis.service import QgisDiscoveryService
from qgsmith.project.context import ProjectContext


class InitError(RuntimeError):
    """Raised when the project cannot be initialized."""


@dataclass(frozen=True)
class InitOptions:
    """Inputs that control how the project is prepared."""

    distribution: str | None = None
    profile: str | None = None
    no_venv: bool = False
    no_vscode: bool = False


# QGIS distributions and the environment types they map to. Distribution
# names are user-facing (CLI --qgis), environment types come from
# discovery providers; both differ for vanilla QGIS ("vanilla" vs
# "native"/"osgeo4w").
_DISTRIBUTION_BY_TYPE = {
    "native": "vanilla",
    "osgeo4w": "vanilla",
    "flatpak": "vanilla-flatpak",
    "nextgis": "nextgis",
    "nextgis_flatpak": "nextgis-flatpak",
}

_DEFAULT_PREFERENCE = (
    "nextgis",
    "vanilla",
    "vanilla-flatpak",
    "nextgis-flatpak",
)


def _environment_distribution(environment: QgisEnvironment) -> str:
    return _DISTRIBUTION_BY_TYPE.get(
        environment.environment_type.value,
        environment.environment_type.value,
    )


class ProjectConfigurator:
    """Prepare a project: select QGIS, profile, venv and VS Code settings."""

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
        self._discovery_service = discovery_service or QgisDiscoveryService(
            QgisDiscoveryProviderFactory().for_current_platform(),
            QgisProbe(),
        )

    def initialize(
        self,
        options: InitOptions,
        progress: Callable[[str], None] | None = None,
    ) -> Configuration:
        log = progress or (lambda _: None)
        environment, distribution = self._select_environment(
            options.distribution, log
        )
        log(f":: Selected QGIS {environment.version} ({distribution})")
        log(f"::   QGIS:   {environment.command.executable}")
        log(f"::   Python: {environment.python_command.executable}")
        profiles = self._profile_probe.probe(environment)
        profile = self._select_profile(profiles, options.profile)
        log(f":: Selected profile: {profile.name} ({profile.plugins_directory})")
        target = QgisTarget(
            distribution=distribution,
            environment=environment,
            profile=profile.name,
            profiles_root=profiles.root,
            profile_dir=profile.directory,
            plugins_dir=profile.plugins_directory,
        )
        existing = self._configuration.read_or_default()
        venv = self._ensure_venv(environment, options.no_venv, existing.venv)
        log(f":: venv: {venv}" if venv else ":: venv: skipped")
        updated_targets = dict(existing.targets)
        updated_targets[distribution] = target
        configuration = Configuration(
            discovered=existing.discovered,
            targets=updated_targets,
            active=distribution,
            venv=venv,
        )
        self._configuration.write(configuration)
        if not options.no_vscode:
            log(":: Configuring VS Code")
            self._configure_vscode(environment)
        return configuration

    def _preferred_environment(
        self, environments: tuple[QgisEnvironment, ...]
    ) -> tuple[QgisEnvironment, str] | None:
        for preferred in _DEFAULT_PREFERENCE:
            matches = [
                environment
                for environment in environments
                if _environment_distribution(environment) == preferred
            ]
            if matches:
                return self._newest(matches), preferred
        return None

    @staticmethod
    def _newest(
        environments: list[QgisEnvironment],
    ) -> QgisEnvironment:
        return max(
            environments, key=lambda env: _version_key(env.version)
        )

    def _select_environment(
        self, distribution: str | None, log: Callable[[str], None]
    ) -> tuple[QgisEnvironment, str]:
        configuration = self._configuration.read_or_default()
        environments = configuration.discovered
        if not environments:
            log(":: No cached environments; running discovery")
            report = self._discovery_service.discover_with_report()
            environments = report.environments
            self._configuration.write_discovered(environments)
            for failure in report.failures:
                log(f"::   probe failed: {failure}")
        if not environments:
            raise InitError(
                "No usable QGIS runtime found; install QGIS or run "
                "`qgsmith qgis detect`"
            )
        log(f":: {len(environments)} QGIS runtime(s) available:")
        for environment in environments:
            log(
                f"::   - QGIS {environment.version} "
                f"({_environment_distribution(environment)}) "
                f"at {environment.command.executable}"
            )
        if distribution is not None:
            return self._matching_distribution(environments, distribution)
        preferred = self._preferred_environment(environments)
        if preferred is not None:
            return preferred
        raise InitError(
            "No usable QGIS runtime found; install QGIS or run "
            "`qgsmith qgis detect`"
        )

    def _matching_distribution(
        self,
        environments: tuple[QgisEnvironment, ...],
        distribution: str,
    ) -> tuple[QgisEnvironment, str]:
        for environment in environments:
            if _environment_distribution(environment) == distribution:
                return environment, distribution
        available = ", ".join(
            sorted({_environment_distribution(env) for env in environments})
        )
        raise InitError(
            f"No QGIS runtime for distribution '{distribution}'; "
            f"available: {available}"
        )

    def _select_profile(
        self, profiles: QgisProfiles, profile_name: str | None
    ) -> QgisProfile:
        if profile_name is not None:
            return profiles.by_name(profile_name)
        if len(profiles.profiles) == 1:
            return profiles.profiles[0]
        for profile in profiles.profiles:
            if profile.name == "default":
                return profile
        available = ", ".join(p.name for p in profiles.profiles)
        raise InitError(
            f"Multiple QGIS profiles found; pass --profile with one of: "
            f"{available}"
        )

    def _ensure_venv(
        self,
        environment: QgisEnvironment,
        no_venv: bool,
        existing: Path | None,
    ) -> Path | None:
        if no_venv:
            return existing
        if environment.environment_type.value in (
            "flatpak",
            "nextgis_flatpak",
        ):
            # Flatpak Python lives inside the sandbox and is not runnable
            # from the host, so a venv would not be usable.
            return existing
        venv_path = existing or (self._project.root / ".venv")
        if not venv_path.exists():
            try:
                subprocess.run(
                    environment.python_command.invocation(
                        "-m",
                        "venv",
                        "--system-site-packages",
                        str(venv_path),
                    ),
                    check=True,
                    capture_output=True,
                    text=True,
                )
            except (OSError, subprocess.CalledProcessError):
                return None
        self._install_editable(venv_path)
        return venv_path

    def _install_editable(self, venv_path: Path) -> None:
        python = (
            venv_path / "Scripts" / "python.exe"
            if (venv_path / "Scripts" / "python.exe").is_file()
            else venv_path / "bin" / "python"
        )
        if not python.is_file():
            return
        try:
            subprocess.run(
                [str(python), "-m", "pip", "install", "-e", ".[dev]"],
                cwd=self._project.root,
                check=False,
                capture_output=True,
                text=True,
            )
        except OSError:
            pass

    def _configure_vscode(self, environment: QgisEnvironment) -> None:
        VscodeConfigurator(self._project).update(
            QgisPythonEditorConfigurationFactory(self._project).create(
                environment
            )
        )


def _version_key(version: str) -> tuple[int, ...]:
    """Sort QGIS versions numerically (``3.9`` < ``3.10`` < ``4.0``)."""
    parts: list[int] = []
    for chunk in version.split("."):
        digits = "".join(character for character in chunk if character.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts)
