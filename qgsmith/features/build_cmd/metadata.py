"""Render QGIS ``metadata.txt`` from ``pyproject.toml`` settings."""

from typing import Any

from qgsmith.project.context import ProjectContext


class MetadataError(RuntimeError):
    """Raised when required QGIS metadata cannot be derived."""


class MetadataRenderer:
    """Build the ``metadata.txt`` payload for one project.

    QGIS requires ``metadata.txt`` in the plugin root at load time. qgsmith
    generates it from ``[project]`` and ``[tool.qgsmith]`` so that version
    and description live in exactly one place. The renderer is deliberately
    tolerant of missing optional fields: QGIS only requires ``name``,
    ``description``, ``version``, ``author`` and ``email``.
    """

    def render(self, project: ProjectContext) -> str:
        """Return the ``metadata.txt`` text for ``project``."""
        project_settings = project.project_settings
        qgsmith_settings = project.qgsmith_settings
        version = self._required(project_settings, "version", project)
        description = self._required(
            project_settings, "description", project
        )
        author, email = self._author(project_settings, project)
        lines = {
            "name": project.name,
            "description": description.splitlines()[0],
            "about": description,
            "version": str(version),
            "author": author,
            "email": email,
            "qgisMinimumVersion": self._required(
                qgsmith_settings, "qgis-min-version", project
            ),
        }
        optional = {
            "qgisMaximumVersion": "qgis-max-version",
            "category": "category",
            "homepage": "homepage",
            "repository": "repository",
            "tracker": "tracker",
            "icon": "icon",
        }
        for metadata_key, qgsmith_key in optional.items():
            value = qgsmith_settings.get(qgsmith_key)
            if value:
                lines[metadata_key] = str(value)
        tags = qgsmith_settings.get("tags")
        if tags:
            lines["tags"] = ", ".join(str(tag) for tag in tags)
        if qgsmith_settings.get("experimental"):
            lines["experimental"] = "True"
        return self._serialize(lines)

    @staticmethod
    def _required(
        settings: dict[str, Any], key: str, project: ProjectContext
    ) -> Any:
        value = settings.get(key)
        if value is None or value == "":
            raise MetadataError(
                f"{project.root / 'pyproject.toml'} is missing "
                f"required key '{key}'"
            )
        return value

    @staticmethod
    def _author(
        project_settings: dict[str, Any], project: ProjectContext
    ) -> tuple[str, str]:
        authors = project_settings.get("authors")
        if not isinstance(authors, list) or not authors:
            raise MetadataError(
                f"{project.root / 'pyproject.toml'} is missing "
                "'[project].authors'"
            )
        first = authors[0]
        if not isinstance(first, dict):
            raise MetadataError(
                "The first entry of '[project].authors' must be a table"
            )
        author = first.get("name")
        email = first.get("email")
        if not isinstance(author, str) or not author:
            raise MetadataError(
                "The first entry of '[project].authors' has no name"
            )
        if not isinstance(email, str) or not email:
            raise MetadataError(
                "The first entry of '[project].authors' has no email"
            )
        return author, email

    @staticmethod
    def _serialize(lines: dict[str, str]) -> str:
        """Serialize key/value pairs as an INI document under [general]."""
        parts = ["[general]"]
        for key, value in lines.items():
            parts.append(f"{key}={value}")
        return "\n".join(parts) + "\n"
