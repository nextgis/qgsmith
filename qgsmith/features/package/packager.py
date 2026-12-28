"""Create a distributable zip archive for a QGIS plugin."""

import os
import stat
import zipfile
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

from qgsmith.features.build.output import BuildDirectory
from qgsmith.features.build.versions import plugin_version
from qgsmith.features.project.context import ProjectContext
from qgsmith.features.project.paths import filename


class PackError(RuntimeError):
    """Raised when the plugin cannot be packaged."""


@dataclass(frozen=True)
class PackOptions:
    """Select an archive output directory for this invocation."""

    output: Path | None = None


class PluginPackager:
    """Archive just the shared build payload in reproducible ZIP order."""

    def __init__(self, project: ProjectContext):
        self._project = project

    def pack(self, options: PackOptions | None = None) -> Path:
        """Write the archive atomically and retain the shared plugin build."""
        options = options or PackOptions()
        package = self._project.package_name
        version = self._project.project_settings.get("version", "")
        if not version:
            raise PackError(
                f"{self._project.root / 'pyproject.toml'} has no "
                "[project].version"
            )
        name = filename(
            self._project.settings("package").get(
                "filename", "{package}-{version}.zip"
            ),
            {
                "package": package,
                "version": plugin_version(version),
            },
            ".zip",
            "package.filename",
        )
        output = options.output or self._project.output_directory(
            "package", "dist"
        )
        output = Path(os.path.abspath(output))
        archive = output / name
        build = BuildDirectory(self._project)
        source = self._project.source_root
        if archive.resolve() != archive or archive.is_relative_to(
            build.root / package
        ):
            raise PackError(f"Unsafe archive output: {archive}")
        if source != self._project.root and archive.is_relative_to(source):
            raise PackError(
                f"Archive output overlaps plugin sources: {archive}"
            )

        def verify_inputs(inputs: frozenset[Path]) -> None:
            if any(path.resolve() == archive for path in inputs):
                raise PackError(
                    f"Archive would overwrite a build input: {archive}"
                )

        with build.prepared(
            release=True, check_inputs=verify_inputs
        ) as result:
            output.mkdir(parents=True, exist_ok=True)
            self._write_archive(archive, build.root, result.paths())
        return archive

    @staticmethod
    def _write_archive(archive: Path, root: Path, paths: list[Path]) -> None:
        with NamedTemporaryFile(dir=archive.parent, delete=False) as stream:
            temporary = Path(stream.name)
        try:
            with zipfile.ZipFile(temporary, "w") as output:
                for path in paths:
                    entry = zipfile.ZipInfo(path.as_posix())
                    entry.compress_type = zipfile.ZIP_DEFLATED
                    entry.create_system = 3
                    entry.external_attr = (stat.S_IFREG | 0o644) << 16
                    output.writestr(entry, (root / path).read_bytes())
            temporary.replace(archive)
        finally:
            temporary.unlink(missing_ok=True)
