"""Build a QGIS plugin into a mapping of source files to plugin paths."""

import fnmatch
import subprocess
from dataclasses import dataclass
from pathlib import Path

from qgsmith.features.build_cmd.metadata import MetadataRenderer
from qgsmith.project.context import ProjectContext


class BuildError(RuntimeError):
    """Raised when the plugin cannot be built."""


@dataclass(frozen=True)
class BuildResult:
    """Source-to-plugin-path mapping and generated metadata text."""

    mapping: dict[Path, Path]
    metadata: str


class PluginBuilder:
    """Collect plugin files and generate build artifacts.

    The builder does not write to ``src/``: generated files (compiled
    translations, ``metadata.txt``) are produced in memory or in the
    caller-provided staging directory. This keeps the repository free of
    build artifacts and lets ``install`` and ``pack`` share the same logic.
    """

    def __init__(self, project: ProjectContext):
        self._project = project
        self._metadata = MetadataRenderer()

    def build(self) -> BuildResult:
        """Return the plugin mapping and rendered ``metadata.txt``."""
        self._compile_translations()
        mapping = self._create_mapping()
        metadata = self._metadata.render(self._project)
        plugin_path = Path(self._project.name) / "metadata.txt"
        mapping[self._metadata_path()] = plugin_path
        return BuildResult(mapping=mapping, metadata=metadata)

    def _create_mapping(self) -> dict[Path, Path]:
        result: dict[Path, Path] = {}
        result.update(self._create_sources_mapping())
        result.update(self._create_data_mapping())
        result.update(self._create_readme_mapping())
        result.update(self._create_license_mapping())
        return result

    def _create_sources_mapping(self) -> dict[Path, Path]:
        project_root = self._project.root
        source_root = self._project.source_root
        excluded = self._exclude_paths()
        plugin_root = Path(self._project.name)
        return {
            path.absolute(): plugin_root / path.relative_to(source_root)
            for path in source_root.rglob("*.py")
            if path.absolute() not in excluded
        }

    def _create_data_mapping(self) -> dict[Path, Path]:
        settings = self._project.qgsmith_settings.get("package-data")
        if not isinstance(settings, dict):
            return {}
        source_root = self._project.root / "src"
        plugin_root = Path(self._project.name)
        result: dict[Path, Path] = {}
        for package, patterns in settings.items():
            if not isinstance(package, str) or not isinstance(patterns, list):
                continue
            package_path = source_root / package.replace(".", "/")
            for pattern in patterns:
                for path in package_path.rglob(str(pattern)):
                    result[path.absolute()] = plugin_root / path.relative_to(
                        source_root
                    )
        return result

    def _create_readme_mapping(self) -> dict[Path, Path]:
        readme = self._project.project_settings.get("readme")
        if readme is None:
            return {}
        if isinstance(readme, str):
            readme_path = self._project.root / readme
        elif isinstance(readme, dict) and isinstance(readme.get("file"), str):
            readme_path = self._project.root / readme["file"]
        else:
            return {}
        if not readme_path.is_file():
            return {}
        return {
            readme_path.absolute(): Path(self._project.name) / readme_path.name
        }

    def _create_license_mapping(self) -> dict[Path, Path]:
        license_setting = self._project.project_settings.get("license")
        if not isinstance(license_setting, dict):
            return {}
        license_file = license_setting.get("file")
        if not isinstance(license_file, str):
            return {}
        license_path = self._project.root / license_file
        if not license_path.is_file():
            return {}
        return {
            license_path.absolute(): Path(self._project.name) / license_path.name
        }

    def _exclude_paths(self) -> set[Path]:
        patterns = self._project.qgsmith_settings.get("exclude-files", [])
        if not isinstance(patterns, list):
            return set()
        patterns = [pattern for pattern in patterns if isinstance(pattern, str)]
        excluded: set[Path] = set()
        for path in self._project.root.rglob("*"):
            relative = path.relative_to(self._project.root).as_posix()
            if any(
                fnmatch.fnmatch(relative, pattern)
                or relative.startswith(pattern.rstrip("/*") + "/")
                for pattern in patterns
            ):
                excluded.add(path.absolute())
        return excluded

    def _metadata_path(self) -> Path:
        # metadata.txt is never written to src/; the build result carries
        # the rendered text and a synthetic path that install/pack writes
        # into the staging directory.
        return self._project.root / "build" / "metadata.txt"

    def _compile_translations(self) -> None:
        settings = self._project.qgsmith_settings.get("translations")
        if not isinstance(settings, dict):
            return
        patterns = settings.get("ts-files", [])
        if not isinstance(patterns, list):
            return
        ts_paths = [
            path
            for pattern in patterns
            for path in self._project.root.rglob(str(pattern))
        ]
        if not ts_paths:
            return
        command = ["lrelease"]
        if settings.get("no-obsolete"):
            command.append("-noobsolete")
        command.extend(str(path) for path in ts_paths)
        self._run(command, "lrelease")

    @staticmethod
    def _run(command: list[str], tool: str) -> None:
        try:
            subprocess.run(
                command,
                check=True,
                capture_output=True,
                text=True,
            )
        except FileNotFoundError as error:
            raise BuildError(
                f"{tool} is not available on PATH; install Qt tools or "
                "disable the corresponding build step"
            ) from error
        except subprocess.CalledProcessError as error:
            raise BuildError(
                f"{tool} failed: {error.stderr.strip() or error.stdout.strip()}"
            ) from error
