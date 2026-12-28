"""Create a distributable zip archive for a QGIS plugin."""

import zipfile
from dataclasses import dataclass
from pathlib import Path

from qgsmith.features.build_cmd.builder import BuildResult, PluginBuilder
from qgsmith.project.context import ProjectContext


class PackError(RuntimeError):
    """Raised when the plugin cannot be packaged."""


@dataclass(frozen=True)
class PackOptions:
    """Inputs that control where and how the archive is written."""

    output: Path | None = None
    keep_build: bool = False


class PluginPackager:
    """Package a plugin into the layout expected by the QGIS repository.

    The archive contains a single top-level directory named after the
    plugin, so extracting it into ``python/plugins`` never mixes files
    with other plugins. ``metadata.txt`` is written from the rendered
    build metadata; ``pyproject.toml``, ``tests/`` and ``__pycache__``
    never reach the archive because the builder's mapping only includes
    plugin sources and declared package data.
    """

    def __init__(self, project: ProjectContext):
        self._project = project

    def pack(self, options: PackOptions | None = None) -> Path:
        """Write the archive and return its path."""
        options = options or PackOptions()
        version = str(self._project.project_settings.get("version", ""))
        if not version:
            raise PackError(
                f"{self._project.root / 'pyproject.toml'} has no "
                "[project].version"
            )
        build = PluginBuilder(self._project).build(release=True)
        output_directory = (
            options.output
            if options.output is not None
            else self._project.root / "dist"
        )
        output_directory.mkdir(parents=True, exist_ok=True)
        archive_path = (
            output_directory / f"{self._project.name}-{version}.zip"
        )
        staging_directory = output_directory / f".{self._project.name}-build"
        self._write_staging(staging_directory, build)
        self._write_archive(archive_path, staging_directory)
        if not options.keep_build:
            self._remove_staging(staging_directory)
        return archive_path

    def _write_staging(
        self,
        staging: Path,
        build: BuildResult,
    ) -> None:
        self._remove_staging(staging)
        staging.mkdir(parents=True)
        for source, relative in build.mapping.items():
            if relative.name == "metadata.txt":
                continue
            destination = staging / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(source.read_bytes())
        for relative, data in build.translations.items():
            destination = staging / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
        for relative, content in build.resources.items():
            destination = staging / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(content, encoding="utf-8")
        metadata_path = staging / self._project.name / "metadata.txt"
        metadata_path.parent.mkdir(parents=True, exist_ok=True)
        metadata_path.write_text(build.metadata, encoding="utf-8")

    @staticmethod
    def _write_archive(archive_path: Path, staging: Path) -> None:
        if archive_path.exists():
            archive_path.unlink()
        with zipfile.ZipFile(
            archive_path, "w", zipfile.ZIP_DEFLATED
        ) as archive:
            for path in sorted(staging.rglob("*")):
                if not path.is_file():
                    continue
                archive.write(path, path.relative_to(staging).as_posix())

    @staticmethod
    def _remove_staging(staging: Path) -> None:
        if not staging.exists():
            return
        for path in sorted(staging.rglob("*"), reverse=True):
            if path.is_file() or path.is_symlink():
                path.unlink()
            elif path.is_dir():
                path.rmdir()
        staging.rmdir()
