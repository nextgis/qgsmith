# SPDX-License-Identifier: GPL-2.0-or-later

"""Create a distributable zip archive for a QGIS plugin."""

import os
import stat
import zipfile
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

from qgsmith.features.build.output import BuildDirectory
from qgsmith.features.build.versions import plugin_version
from qgsmith.features.project.artifact_receipt import (
    ArtifactReceipt,
    regular_file,
)
from qgsmith.features.project.context import ProjectContext
from qgsmith.features.project.paths import filename
from qgsmith.features.resources.compiler import is_declared_qrc_input
from qgsmith.infrastructure.filesystem.locking import file_lock

PERCENT_ESCAPED_METADATA = b"qgsmith:metadata-percent-escaped"


class PackError(RuntimeError):
    """Raised when the plugin cannot be packaged."""


@dataclass(frozen=True)
class PackOptions:
    """Select the archive directory, regeneration and build cleanup."""

    output: Path | None = None
    force: bool = False
    clean: bool = False


class PluginPackager:
    """Archive just the shared build payload in reproducible ZIP order."""

    def __init__(self, project: ProjectContext):
        self._project = project

    def pack(self, options: PackOptions | None = None) -> Path:
        """Write the archive atomically and retain the shared plugin build."""
        options = options or PackOptions()
        archive = self.archive_target(options)
        receipt = self._receipt_for(archive)
        return self._pack(archive, options, receipt)

    def pack_temporary(self, directory: Path) -> Path:
        """Build a ZIP in a private directory without a receipt."""
        options = PackOptions(output=directory)
        return self._pack(self.archive_target(options), options, None)

    def _pack(
        self,
        archive: Path,
        options: PackOptions,
        receipt: ArtifactReceipt | None,
    ) -> Path:
        build = BuildDirectory(self._project)

        def verify_inputs(inputs: frozenset[Path]) -> None:
            self._check_inputs(archive, inputs, receipt)
            if options.clean and receipt is not None:
                receipt.check_archive(archive)

        def verify_archive() -> None:
            if receipt is not None:
                receipt.check_archive(archive)

        with build.prepared(
            release=True,
            force=options.force,
            clean=options.clean,
            check_inputs=verify_inputs,
            before_publish=verify_archive,
        ) as result:
            archive.parent.mkdir(parents=True, exist_ok=True)
            self._write_archive(archive, build.root, result.paths(), receipt)
        return archive

    def archive_target(self, options: PackOptions | None = None) -> Path:
        """Resolve and validate the archive location without writing it."""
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

        return archive

    def check_inputs(self, archive: Path, inputs: frozenset[Path]) -> None:
        """Reject input collisions with the archive and its state paths."""
        self._check_inputs(archive, inputs, self._receipt_for(archive))

    def _check_inputs(
        self,
        archive: Path,
        inputs: frozenset[Path],
        receipt: ArtifactReceipt | None,
    ) -> None:
        resolved = {path.resolve() for path in inputs}
        if archive in resolved:
            raise PackError(
                f"Archive would overwrite a build input: {archive}"
            )
        state_paths = (
            (receipt.archive_receipt(archive), receipt.lock_path)
            if receipt is not None
            else ()
        )
        if resolved.intersection(state_paths):
            raise PackError(f"Archive state overlaps a build input: {archive}")
        for target in (archive, *state_paths):
            if is_declared_qrc_input(self._project, target):
                raise PackError(
                    "Archive output overlaps a declared Qt resource input: "
                    f"{target}"
                )

    def _receipt_for(self, archive: Path) -> ArtifactReceipt:
        try:
            configured = self._project.output_directory("package", "dist")
        except ValueError:
            # An explicit output can be used without a valid default.
            configured = None
        state = None
        if archive.parent != configured:
            state = self._project.root / ".qgsmith" / "archives"
            if state.resolve() != state:
                raise PackError(f"Unsafe archive state directory: {state}")
        return ArtifactReceipt(
            self._project.root,
            archive.parent,
            self._project.package_name,
            state,
        )

    @staticmethod
    def _write_archive(
        archive: Path,
        root: Path,
        paths: list[Path],
        receipt: ArtifactReceipt | None,
    ) -> None:
        with NamedTemporaryFile(dir=archive.parent, delete=False) as stream:
            temporary = Path(stream.name)
        try:
            with zipfile.ZipFile(temporary, "w") as output:
                # The renderer escapes metadata for QGIS. Record that in the
                # ZIP so readers can distinguish it from literal external text.
                output.comment = PERCENT_ESCAPED_METADATA
                for path in paths:
                    entry = zipfile.ZipInfo(path.as_posix())
                    entry.compress_type = zipfile.ZIP_DEFLATED
                    entry.create_system = 3
                    entry.external_attr = (stat.S_IFREG | 0o644) << 16
                    output.writestr(entry, (root / path).read_bytes())
            if receipt is None:
                os.link(temporary, archive)
                return
            if receipt.lock_path.parent.resolve() != receipt.lock_path.parent:
                raise PackError(
                    f"Unsafe archive state path: {receipt.lock_path}"
                )
            receipt.lock_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                regular_file(receipt.lock_path)
            except FileNotFoundError:
                pass
            with file_lock(receipt.lock_path):
                receipt.publish_archive(archive, temporary)
        finally:
            temporary.unlink(missing_ok=True)
