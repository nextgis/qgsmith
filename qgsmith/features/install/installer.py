"""Install and uninstall a built plugin into a target directory."""

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from qgsmith.features.build_cmd.builder import BuildResult, PluginBuilder
from qgsmith.features.config.configuration import (
    ConfigurationCache,
    ConfigurationError,
)
from qgsmith.features.install.profiles import QgisDistribution
from qgsmith.infrastructure.files import AtomicTextWriter
from qgsmith.project.context import ProjectContext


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
        writer: AtomicTextWriter | None = None,
        configuration_cache: ConfigurationCache | None = None,
    ):
        self._project = project
        self._writer = writer or AtomicTextWriter()
        self._configuration = configuration_cache or ConfigurationCache(
            project.root
        )

    def install(self, options: InstallOptions) -> Path:
        plugin_path = self._plugin_path(options)
        if plugin_path.exists() and not options.force:
            raise InstallError(
                f"{plugin_path} already exists; pass --force to overwrite"
            )
        build = PluginBuilder(self._project).build()
        self._remove(plugin_path)
        plugin_path.mkdir(parents=True, exist_ok=True)
        self._stage_and_place(build, plugin_path, options)
        return plugin_path

    def uninstall(self, options: InstallOptions) -> Path:
        plugin_path = self._plugin_path(options)
        if not plugin_path.exists():
            raise InstallError(f"{plugin_path} is not installed")
        if options.interactive and not self._confirm(
            f"Remove {self._project.name} from {plugin_path}?"
        ):
            raise InstallError("Uninstallation cancelled")
        self._remove(plugin_path)
        return plugin_path

    def _plugin_path(self, options: InstallOptions) -> Path:
        if options.output is not None:
            return options.output / self._project.name
        try:
            configuration = self._configuration.read()
        except ConfigurationError as error:
            raise InstallError(str(error)) from error
        if options.distribution is not None:
            key = options.distribution.value
            if key not in configuration.targets:
                available = ", ".join(configuration.targets) or "<none>"
                raise InstallError(
                    f"No configured target for '{key}'; available: {available}. "
                    "Run `qgsmith init` first."
                )
            target = configuration.targets[key]
        else:
            target = configuration.active_target
        return target.plugins_dir / self._project.name

    def _stage_and_place(
        self,
        build: BuildResult,
        plugin_path: Path,
        options: InstallOptions,
    ) -> None:
        metadata_path = plugin_path / "metadata.txt"
        self._writer.write(metadata_path, build.metadata)
        for source, relative in build.mapping.items():
            if relative.name == "metadata.txt":
                continue
            destination = plugin_path / relative.relative_to(
                self._project.name
            )
            destination.parent.mkdir(parents=True, exist_ok=True)
            if options.editable:
                self._link(source, destination)
            else:
                shutil.copy2(source, destination)

    @staticmethod
    def _link(source: Path, destination: Path) -> None:
        if destination.exists() or destination.is_symlink():
            destination.unlink()
        if os.name == "nt":
            PluginInstaller._windows_link(source, destination)
            return
        destination.symlink_to(source)

    @staticmethod
    def _windows_link(source: Path, destination: Path) -> None:
        """Create a directory junction on Windows without admin rights.

        ``symlink_to`` needs SeCreateSymbolicLinkPrivilege; junctions
        (``mklink /J``) do not. Single files cannot be junctioned, so
        they fall back to a copy.
        """
        if source.is_dir():
            result = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(destination), str(source)],
                capture_output=True,
                text=True,
                check=False,
            )
            if result.returncode == 0:
                return
        shutil.copy2(source, destination)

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
