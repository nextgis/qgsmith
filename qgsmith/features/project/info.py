# SPDX-License-Identifier: GPL-2.0-or-later

from dataclasses import dataclass
from pathlib import Path

from packaging.version import Version

from qgsmith.features.build.metadata import FLAGS
from qgsmith.features.build.versions import (
    plugin_dependencies,
    plugin_version,
    qgis_bounds,
)
from qgsmith.features.forms.compiler import form_targets
from qgsmith.features.i18n.config import project_config
from qgsmith.features.resources.compiler import collections

from .configuration import ConfigurationCache, ConfigurationError, QgisTarget
from .context import ProjectContext
from .metadata import MetadataError, original_fields, single_line


@dataclass(frozen=True)
class ProjectInfo:
    """Describe project inputs, output locations and the saved QGIS choice.

    The saved choice does not establish that QGIS or DevTools is available.
    Component paths are project-relative and catalog entries are configured
    patterns; the report does not verify generated artifacts.
    """

    project: ProjectContext
    metadata: dict[str, str | bool]
    version: str | None
    requires_python: str | None
    qgis_bounds: tuple[str, str] | None
    requires_plugins: tuple[str, ...]
    configuration: Path
    target: QgisTarget | None
    selection_warning: str | None
    forms: tuple[str, ...]
    resources: tuple[str, ...]
    catalogs: dict[str, tuple[str, ...]]
    build_directory: Path
    distribution_directory: Path

    @classmethod
    def read(cls, project: ProjectContext) -> "ProjectInfo":
        """Inspect the project without probing QGIS or generating files.

        :param project: The already located plugin project.
        :raises ConfigurationError: If the saved configuration is unreadable
            as a qgsmith configuration.
        """
        cache = ConfigurationCache(project.root)
        configuration = cache.read_or_default()
        target = None
        selection_warning = None
        if configuration.active is None and len(configuration.targets) > 1:
            selectors = ", ".join(sorted(configuration.targets))
            selection_warning = (
                "Multiple configured targets; run "
                "`qgsmith project setup --qgis SELECTOR` "
                f"with one of: {selectors}"
            )
        elif configuration.targets or configuration.active is not None:
            try:
                target = configuration.active_target
            except ConfigurationError as error:
                selection_warning = str(error)

        settings = project.qgsmith_settings
        project_settings = project.project_settings
        version = (
            plugin_version(project_settings["version"])
            if "version" in project_settings
            else None
        )
        dependencies = plugin_dependencies(
            settings.get("requires-plugins", [])
        )
        return cls(
            project=project,
            metadata=_metadata(project, version),
            version=version,
            requires_python=single_line(
                project_settings["requires-python"], "requires-python"
            )
            if "requires-python" in project_settings
            else None,
            qgis_bounds=qgis_bounds(settings["requires-qgis"])
            if "requires-qgis" in settings
            else None,
            requires_plugins=tuple(dependencies.split(","))
            if dependencies
            else (),
            configuration=cache.path,
            target=target,
            selection_warning=selection_warning,
            forms=tuple(
                source.relative_to(project.root).as_posix()
                for _, source in form_targets(project)
            ),
            resources=tuple(item.origin for item in collections(project)),
            catalogs={
                name: tuple(pattern for pattern, _ in domain.catalogs)
                for name, domain in project_config(project).domains.items()
                if domain.catalogs
            },
            build_directory=project.output_directory("build", "build"),
            distribution_directory=project.output_directory("package", "dist"),
        )


def _metadata(
    project: ProjectContext, version: str | None
) -> dict[str, str | bool]:
    settings = project.qgsmith_settings
    result: dict[str, str | bool] = dict(original_fields(project))
    for key in ("category", "icon"):
        if key in settings:
            result[key] = single_line(settings[key], key)

    if "authors" in project.project_settings:
        authors = project.project_settings["authors"]
        if (
            not isinstance(authors, list)
            or not authors
            or not isinstance(authors[0], dict)
        ):
            raise MetadataError("Expected project.authors")
        result["author"] = single_line(authors[0].get("name"), "authors.name")
        result["email"] = single_line(authors[0].get("email"), "authors.email")

    if version is not None:
        result["experimental"] = Version(version).is_prerelease
    for key, field in FLAGS.items():
        if key not in settings:
            continue
        value = settings[key]
        if not isinstance(value, bool):
            raise MetadataError(f"{key} must be a boolean")
        result[field] = value
    return result
