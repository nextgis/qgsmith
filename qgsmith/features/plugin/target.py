# SPDX-License-Identifier: GPL-2.0-or-later

import re
from pathlib import Path

from qgsmith.features.profile.probe import (
    ProfileKind,
    QgisProfile,
    QgisProfileProbe,
)
from qgsmith.features.profile.resolver import ProfileCatalog, ProfileError
from qgsmith.features.project.configuration import (
    ConfigurationCache,
    ConfigurationError,
    QgisTarget,
)
from qgsmith.features.project.context import ProjectContext
from qgsmith.features.qgis.distribution import (
    QgisDistribution,
    environment_distribution,
)
from qgsmith.features.qgis.models import QgisCommand
from qgsmith.features.qgis.probe import QgisProbeError
from qgsmith.features.qgis.selection import (
    QgisEnvironmentSelector,
    QgisSelectorInputError,
    same_command,
)
from qgsmith.features.qgis.service import QgisDiscoveryService

from .autoload import PluginAutoload

_QGIS_MAJOR = re.compile(r"([34])\.[0-9]+(?:\.[0-9]+)?(?:[-+ ].+)?")


class PluginProfileError(ValueError):
    """Report a missing or ambiguous profile for plugin operations."""


def configured_target(
    cache: ConfigurationCache, qgis: str | None
) -> QgisTarget:
    """Return the selected configured installation and its saved profile."""
    try:
        configuration = cache.read()
        if qgis is None:
            return configuration.active_target
    except ConfigurationError as error:
        raise PluginProfileError(str(error)) from error

    service = QgisDiscoveryService.for_current_platform()
    report = service.discover_with_report()
    try:
        environment = QgisEnvironmentSelector(report.environments).select(qgis)
    except QgisSelectorInputError:
        path = Path(qgis)
        if (
            not path.is_absolute()
            or not path.is_file()
            or any(
                env.command.executable.resolve() == path.resolve()
                for env in report.environments
            )
        ):
            raise
        environment = service.probe_command(QgisCommand(path))
    target = configuration.targets.get(environment_distribution(environment))
    if target is None or not same_command(target.command, environment.command):
        raise PluginProfileError(
            "No configured profile for the selected QGIS runtime. "
            "Run `qgsmith project setup --qgis …` first."
        )
    return target


def resolve_plugin_profile(
    project: ProjectContext,
    *,
    qgis: str | None = None,
    name: str | None = None,
    isolated: bool | None = None,
) -> QgisProfile:
    """Resolve an existing plugin profile without saving the selection.

    With no override use the saved target; isolated profiles can also be
    selected independently inside the project.
    """
    cache = ConfigurationCache(project.root)
    kind = {True: ProfileKind.ISOLATED, False: ProfileKind.USER}.get(isolated)
    try:
        if name is not None:
            ProfileCatalog.validate_name(name)
        if kind is ProfileKind.ISOLATED and qgis is None:
            catalog = ProfileCatalog(project_root=project.root)
            # An explicit scope works before setup.
            configuration = cache.read_or_default()
            try:
                saved = configuration.active_target.selected_profile
            except ConfigurationError:
                saved = None
            return catalog.resolve(name, kind, saved=saved)
        target = configured_target(cache, qgis)
        saved = target.selected_profile
        catalog = target.profile_catalog(project.root)
        if (
            kind is not ProfileKind.ISOLATED
            and catalog.user_root is None
            and (kind is ProfileKind.USER or name is not None)
        ):
            environment = (
                QgisDiscoveryService.for_current_platform().probe_command(
                    target.command
                )
            )
            profiles = QgisProfileProbe().probe(environment)
            catalog = ProfileCatalog(
                profiles.root, project.root, profiles.profiles
            )
        return catalog.resolve(name, kind, saved=saved)
    except (ProfileError, ConfigurationError) as error:
        raise PluginProfileError(str(error)) from error


def configured_plugin_profile(
    project: ProjectContext, target: QgisTarget
) -> QgisProfile:
    """Validate the saved profile and paths before using them for I/O."""
    try:
        return target.profile_catalog(project.root).resolve(
            saved=target.selected_profile
        )
    except (ProfileError, ValueError) as error:
        raise PluginProfileError(str(error)) from error


def resolve_plugin_autoload(
    project: ProjectContext,
    profile: QgisProfile,
    *,
    qgis: str | None = None,
) -> PluginAutoload | None:
    """Use an existing INI or verify the selected runtime's settings layout.

    Return None if a fresh profile has no identifiable settings file.
    """
    package = project.package_name
    existing = PluginAutoload.find(profile.directory, package)
    if existing is not None:
        return existing
    cache = ConfigurationCache(project.root)
    if qgis is not None:
        command = configured_target(cache, qgis).command
    else:
        configuration = cache.read_or_default()
        command = configuration.preferred_command
        if command is None:
            try:
                command = configuration.active_target.command
            except ConfigurationError:
                return None
    major = _probe_settings_major(command)
    return PluginAutoload.find(profile.directory, package, major=major)


def _probe_settings_major(command: QgisCommand) -> int | None:
    service = QgisDiscoveryService.for_current_platform()
    try:
        environment = service.probe_command(command)
    except (QgisProbeError, QgisSelectorInputError):
        return None
    if environment_distribution(environment) not in (
        QgisDistribution.VANILLA,
        QgisDistribution.VANILLA_FLATPAK,
    ):
        return None
    version = _QGIS_MAJOR.fullmatch(environment.version.strip())
    return int(version[1]) if version else None


def check_profile_path(path: Path) -> None:
    """Reject relative paths and redirects, including dangling links."""
    try:
        ProfileCatalog.check_path(path)
    except ProfileError as error:
        raise PluginProfileError(str(error)) from error
