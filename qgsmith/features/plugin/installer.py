"""Install and uninstall a built plugin into a target directory."""

import json
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from os import walk
from os.path import samestat
from pathlib import Path
from tempfile import TemporaryDirectory

from qgsmith.features.build.builder import BuildResult
from qgsmith.features.build.output import BuildDirectory
from qgsmith.features.project.configuration import (
    ConfigurationCache,
    ConfigurationError,
)
from qgsmith.features.project.context import ProjectContext
from qgsmith.features.project.editable_targets import EditableTargets
from qgsmith.features.qgis.distribution import environment_distribution
from qgsmith.features.qgis.selection import (
    QgisEnvironmentSelector,
    same_command,
)
from qgsmith.features.qgis.service import QgisDiscoveryService

_INSTALL_RECEIPT = ".qgsmith-install.json"


class InstallError(RuntimeError):
    """Raised when a plugin cannot be installed or uninstalled."""


@dataclass(frozen=True)
class InstallOptions:
    """Select installation mode, regeneration and owned replacement."""

    qgis: str | None = None
    output: Path | None = None
    editable: bool = False
    force: bool = False


class PluginInstaller:
    """Install a plugin into a configured QGIS target or an explicit output."""

    def __init__(
        self,
        project: ProjectContext,
        configuration_cache: ConfigurationCache | None = None,
    ):
        self._project = project
        self._configuration = configuration_cache or ConfigurationCache(
            project.root
        )

    def install(self, options: InstallOptions) -> Path:
        plugin_path = self._plugin_path(self._plugins_directory(options))
        self._check_destination(plugin_path)
        ownership = None
        if plugin_path.exists():
            if not options.force:
                raise InstallError(
                    f"{plugin_path} already exists; pass --force to overwrite"
                )
            ownership = self._verify_installation(plugin_path)
        if options.editable:
            self._install_linked(plugin_path, ownership, force=options.force)
        else:
            self._install_copy(plugin_path, ownership, force=options.force)
        return plugin_path

    def uninstall(
        self,
        options: InstallOptions,
        *,
        confirm: Callable[[Path], bool] | None = None,
    ) -> Path:
        """Remove a matching qgsmith installation after caller approval.

        Refuse untracked or modified entries, apart from Python bytecode
        caches. Editable links are checked by target, not by source bytes.
        """
        directory = self._plugins_directory(options)
        plugin_path = self._plugin_path(directory)
        self._check_destination(plugin_path)
        if not plugin_path.exists():
            raise InstallError(f"{plugin_path} is not installed")
        ownership = self._verify_installation(plugin_path)
        if confirm is None:
            raise InstallError("Uninstallation requires confirmation")
        original = plugin_path.stat()
        if not confirm(plugin_path):
            raise InstallError("Uninstallation cancelled")
        if options.output is None and options.qgis is None:
            if self._plugins_directory(options) != directory:
                raise InstallError(
                    "Configured target changed during confirmation"
                )
        self._plugin_path(directory)
        self._check_destination(plugin_path)
        if not plugin_path.exists() or not samestat(
            original, plugin_path.stat()
        ):
            raise InstallError("Installation changed during confirmation")
        if self._verify_installation(plugin_path) != ownership:
            raise InstallError("Installation changed during confirmation")
        self._remove(plugin_path)
        return plugin_path

    def _plugin_path(self, directory: Path) -> Path:
        try:
            name = self._project.package_name
        except ValueError as error:
            raise InstallError(str(error)) from error
        destination = directory / name
        if (
            destination.is_symlink()
            or destination.resolve().parent != directory.resolve()
        ):
            raise InstallError(f"Unsafe plugin destination: {destination}")
        return destination

    def _plugins_directory(self, options: InstallOptions) -> Path:
        if options.output is not None:
            return options.output
        try:
            configuration = self._configuration.read()
            if options.qgis is None:
                return configuration.active_target.plugins_dir
        except ConfigurationError as error:
            raise InstallError(str(error)) from error
        report = (
            QgisDiscoveryService.for_current_platform().discover_with_report()
        )
        environment = QgisEnvironmentSelector(report.environments).select(
            options.qgis
        )
        distribution = environment_distribution(environment)
        target = configuration.targets.get(distribution)
        if target is None or not same_command(
            target.command, environment.command
        ):
            raise InstallError(
                "No configured profile for the selected QGIS runtime. "
                "Run `qgsmith project setup --qgis …` first."
            )
        return target.plugins_dir

    def _check_destination(self, plugin_path: Path) -> None:
        target = plugin_path.resolve()
        source = self._project.source_root
        build = BuildDirectory(self._project).root / self._project.name
        if (
            source.is_relative_to(target)
            or (source != self._project.root and target.is_relative_to(source))
            or target.is_relative_to(build)
            or build.is_relative_to(target)
        ):
            raise InstallError(
                f"Installation overlaps project sources or build: {target}"
            )

    def _stage_and_place(
        self,
        build: BuildResult,
        plugin_path: Path,
        place: Callable[[Path, Path], object],
    ) -> None:
        for relative, source in build.mapping.items():
            destination = plugin_path / relative.relative_to(
                self._project.name
            )
            destination.parent.mkdir(parents=True, exist_ok=True)
            place(source, destination)
        for relative, data in build.generated():
            destination = plugin_path / relative.relative_to(
                self._project.name
            )
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)

    def _install_copy(
        self, plugin_path: Path, ownership: bytes | None, *, force: bool
    ) -> None:
        directory = BuildDirectory(self._project)
        with directory.prepared(force=force) as build:
            self._place_copy(build, directory.root, plugin_path, ownership)

    def _place_copy(
        self,
        build: BuildResult,
        root: Path,
        plugin_path: Path,
        ownership: bytes | None,
    ) -> None:
        plugin_path.parent.mkdir(parents=True, exist_ok=True)
        with (
            TemporaryDirectory(
                dir=plugin_path.parent, prefix=".qgsmith-"
            ) as temp,
        ):
            staging = Path(temp) / "package"
            staging.mkdir()
            for path in build.paths():
                destination = staging / path.relative_to(self._project.name)
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(root / path, destination)
            self._record_installation(staging, plugin_path)
            self._replace_installation(staging, plugin_path, ownership)

    def _install_linked(
        self, plugin_path: Path, ownership: bytes | None, *, force: bool
    ) -> None:
        targets = EditableTargets(self._project.root)
        targets.read()
        build, _ = BuildDirectory(self._project).build(force=force)
        with targets.locked():
            self._place_linked(build, plugin_path, ownership, targets)

    def _place_linked(
        self,
        build: BuildResult,
        plugin_path: Path,
        ownership: bytes | None,
        targets: EditableTargets,
    ) -> None:
        parent = plugin_path.parent
        parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=parent, prefix=".qgsmith-") as temp:
            staging = Path(temp) / "package"
            staging.mkdir()
            probe = Path(temp) / "probe"
            self._link(self._project.source_root / "__init__.py", probe)
            probe.unlink()
            self._stage_and_place(build, staging, self._link)
            self._record_installation(staging, plugin_path)
            targets.pin(build.mapping.values())
            self._replace_installation(staging, plugin_path, ownership)

    def _record_installation(self, staged: Path, destination: Path) -> None:
        marker = staged / _INSTALL_RECEIPT
        if marker.exists() or marker.is_symlink():
            raise InstallError(
                f"Reserved installation path: {_INSTALL_RECEIPT}"
            )
        receipt = self._identity(destination)
        receipt["files"] = self._installed_entries(staged)
        marker.write_text(json.dumps(receipt), encoding="utf-8")

    def _verify_installation(
        self, path: Path, *, destination: Path | None = None
    ) -> bytes:
        receipt = path / _INSTALL_RECEIPT
        if not receipt.is_file() or receipt.is_symlink():
            raise InstallError(
                f"Unmanaged installation: {path}; "
                "no qgsmith installation receipt"
            )
        raw = receipt.read_bytes()
        try:
            recorded = json.loads(raw)
        except ValueError as error:
            raise InstallError(
                f"Invalid installation receipt: {receipt}"
            ) from error
        actual = self._identity(destination or path)
        actual["files"] = self._installed_entries(path)
        if recorded != actual:
            raise InstallError(
                f"Unmanaged installation changes at {path}; "
                "review the directory before removing it manually"
            )
        return raw

    def _identity(self, path: Path) -> dict[str, object]:
        return {
            "version": 1,
            "project": str(self._project.root.resolve()),
            "package": self._project.package_name,
            "destination": str(path.resolve()),
        }

    def _installed_entries(self, root: Path) -> dict[str, dict[str, str]]:
        def fail(error: OSError) -> None:
            raise error

        entries = {}
        for directory, folders, files in walk(root, onerror=fail):
            for name in (*folders, *files):
                path = Path(directory) / name
                if path == root / _INSTALL_RECEIPT or self._is_python_cache(
                    root, path
                ):
                    continue
                relative = path.relative_to(root).as_posix()
                entries[relative] = self._entry_identity(path)
        return entries

    @staticmethod
    def _is_python_cache(root: Path, path: Path) -> bool:
        relative = path.relative_to(root)
        return (
            not path.is_symlink()
            and "__pycache__" in relative.parts
            and (path.is_dir() or (path.is_file() and path.suffix == ".pyc"))
        )

    @staticmethod
    def _entry_identity(path: Path) -> dict[str, str]:
        if path.is_symlink():
            return {"link": str(path.readlink())}
        if path.is_dir():
            return {"directory": ""}
        if not path.is_file():
            raise InstallError(f"Unexpected installation entry: {path}")
        return {"sha256": sha256(path.read_bytes()).hexdigest()}

    def _replace_installation(
        self, staging: Path, destination: Path, ownership: bytes | None
    ) -> None:
        self._plugin_path(destination.parent)
        self._check_destination(destination)
        if ownership is None:
            if destination.exists():
                raise InstallError(
                    f"Installation appeared during build: {destination}"
                )
            staging.rename(destination)
            return
        if self._verify_installation(destination) != ownership:
            raise InstallError("Installation changed during build")
        backup = staging.parent.with_name(staging.parent.name + "-previous")
        destination.rename(backup)
        try:
            if (
                self._verify_installation(backup, destination=destination)
                != ownership
            ):
                raise InstallError("Installation changed during replacement")
            staging.rename(destination)
        except BaseException as error:
            if not (destination.exists() or destination.is_symlink()):
                try:
                    backup.rename(destination)
                except OSError as restore_error:
                    raise InstallError(
                        "Cannot restore the previous installation; "
                        f"saved at {backup}"
                    ) from restore_error
            else:
                raise InstallError(
                    "Installation destination changed; "
                    f"previous files saved at {backup}"
                ) from error
            raise
        PluginInstaller._remove(backup)

    @staticmethod
    def _link(source: Path, destination: Path) -> None:
        try:
            destination.symlink_to(source.absolute())
        except OSError as error:
            raise InstallError(
                f"Cannot create a file symlink in {destination.parent}: "
                f"{error}. Editable installation requires symlink support. "
                "On Windows check Developer Mode or symlink permissions. "
                "For a regular installation omit --editable."
            ) from error

    @staticmethod
    def _remove(path: Path) -> None:
        if path.is_symlink() or path.is_file():
            path.unlink()
            return
        if path.is_dir():
            shutil.rmtree(path)
