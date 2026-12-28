"""Install and uninstall a built plugin into a target directory."""

import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from qgsmith.features.build.builder import BuildResult
from qgsmith.features.build.output import BuildDirectory
from qgsmith.features.project.configuration import (
    ConfigurationCache,
    ConfigurationError,
)
from qgsmith.features.project.context import ProjectContext
from qgsmith.features.qgis.distribution import QgisDistribution


class InstallError(RuntimeError):
    """Raised when a plugin cannot be installed or uninstalled."""


@dataclass(frozen=True)
class InstallOptions:
    """Inputs that control where and how the plugin is installed."""

    distribution: QgisDistribution | None = None
    output: Path | None = None
    editable: bool = False
    force: bool = False
    interactive: bool = True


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
        plugin_path = self._plugin_path(options)
        self._check_destination(plugin_path)
        if plugin_path.exists() and not options.force:
            raise InstallError(
                f"{plugin_path} already exists; pass --force to overwrite"
            )
        if options.editable:
            self._install_linked(plugin_path)
        else:
            self._install_copy(plugin_path)
        return plugin_path

    def uninstall(self, options: InstallOptions) -> Path:
        plugin_path = self._plugin_path(options)
        self._check_destination(plugin_path)
        if not plugin_path.exists():
            raise InstallError(f"{plugin_path} is not installed")
        if options.interactive and not self._confirm(
            f"Remove {self._project.name} from {plugin_path}?"
        ):
            raise InstallError("Uninstallation cancelled")
        self._remove(plugin_path)
        return plugin_path

    def _plugin_path(self, options: InstallOptions) -> Path:
        try:
            name = self._project.package_name
        except ValueError as error:
            raise InstallError(str(error)) from error
        directory = self._plugins_directory(options)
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
        except ConfigurationError as error:
            raise InstallError(str(error)) from error
        if options.distribution is not None:
            key = options.distribution.value
            if key not in configuration.targets:
                available = ", ".join(configuration.targets) or "<none>"
                raise InstallError(
                    f"No configured target for '{key}'; "
                    f"available: {available}. "
                    "Run `qgsmith init` first."
                )
            target = configuration.targets[key]
        else:
            target = configuration.active_target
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

    def _install_copy(self, plugin_path: Path) -> None:
        directory = BuildDirectory(self._project)
        with directory.prepared() as build:
            self._place_copy(build, directory.root, plugin_path)

    def _place_copy(
        self, build: BuildResult, root: Path, plugin_path: Path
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
            self._replace_linked(staging, plugin_path)

    def _install_linked(self, plugin_path: Path) -> None:
        build, _ = BuildDirectory(self._project).build()
        parent = plugin_path.parent
        parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=parent, prefix=".qgsmith-") as temp:
            staging = Path(temp) / "package"
            staging.mkdir()
            probe = Path(temp) / "probe"
            self._link(self._project.source_root / "__init__.py", probe)
            probe.unlink()
            self._stage_and_place(build, staging, self._link)
            self._replace_linked(staging, plugin_path)

    @staticmethod
    def _replace_linked(staging: Path, destination: Path) -> None:
        if not (destination.exists() or destination.is_symlink()):
            staging.rename(destination)
            return
        backup = staging.parent.with_name(staging.parent.name + "-previous")
        destination.rename(backup)
        try:
            staging.rename(destination)
        except OSError:
            backup.rename(destination)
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

    @staticmethod
    def _confirm(message: str) -> bool:
        try:
            answer = input(f":: {message} [y/N] ").strip().lower()
        except EOFError:
            return False
        return answer == "y"
