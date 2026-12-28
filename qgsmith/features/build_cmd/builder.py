"""Build a QGIS plugin into a mapping of source files to plugin paths."""

import fnmatch
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from qgsmith.features.build_cmd.metadata import MetadataRenderer
from qgsmith.features.forms.compiler import compile_forms
from qgsmith.features.i18n.compiler import Delivery, analyze_delivery
from qgsmith.project.context import ProjectContext


class BuildError(RuntimeError):
    """Raised when the plugin cannot be built."""


@dataclass(frozen=True)
class BuildResult:
    """Source-to-plugin-path mapping and generated metadata text."""

    mapping: dict[Path, Path]
    metadata: str
    resources: dict[Path, str]
    translations: dict[Path, bytes]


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

    def build(self, *, release: bool = False) -> BuildResult:
        """Return the plugin mapping and rendered ``metadata.txt``."""
        delivery, translations = self.translations(release=release)
        metadata = self._metadata.render(
            self._project, delivery.localized_metadata
        )
        mapping = self._create_mapping()
        if icon := self._project.qgsmith_settings.get("icon"):
            source = self._project.source_root / icon
            mapping[source.absolute()] = Path(self._project.name) / icon
        plugin_path = Path(self._project.name) / "metadata.txt"
        mapping[self._metadata_path()] = plugin_path
        resources = self._generated_modules(delivery.analysis.forms)
        generated = resources.keys() | translations.keys()
        mapping = {k: v for k, v in mapping.items() if v not in generated}
        return BuildResult(mapping, metadata, resources, translations)

    def translations(
        self, *, release: bool
    ) -> tuple[Delivery, dict[Path, bytes]]:
        try:
            delivery = analyze_delivery(self._project)
            files = delivery.compile(self._project, release=release)
            root = Path(self._project.name)
            return delivery, {
                root / path: data for path, data in files.items()
            }
        except (ValueError, OSError, SyntaxError) as error:
            raise BuildError(str(error)) from error

    def verify_translations(self, root: Path) -> None:
        delivery, expected = self.translations(release=True)
        forms = compile_forms(self._project, delivery.analysis.forms)
        for path, code in forms.items():
            target = root / path
            if not target.is_file() or target.read_text("utf-8") != code:
                raise ValueError(f"Missing or outdated form: {path}")
        plugin = root / self._project.name
        manifest = plugin / "i18n/catalogs.json"
        if (
            not expected
            and not manifest.exists()
            and not (
                self._project.qgsmith_settings.get("i18n")
                or any(plugin.rglob("*.qm"))
            )
        ):
            return
        for path, data in expected.items():
            target = root / path
            if not target.is_file() or target.read_bytes() != data:
                raise ValueError(
                    f"Missing or outdated translation artifact: {path}"
                )
        if manifest.is_file() and manifest.relative_to(root) not in expected:
            raise ValueError("Unexpected translator manifest")
        sources = self._create_sources_mapping() | self._create_data_mapping()
        resources = self._compile_resources()
        allowed = (
            set(sources.values()) | set(expected) | set(resources) | set(forms)
        )
        for path in plugin.rglob("*"):
            if (
                path.suffix in {".py", ".ui", ".qm"}
                and path.relative_to(root) not in allowed
            ):
                raise ValueError(f"Unexpected release file: {path.name}")
        generated = expected.keys() | resources.keys()
        for source, path in sources.items():
            if path.suffix not in {".py", ".ui", ".qm"} or path in generated:
                continue
            target = root / path
            if (
                not target.is_file()
                or target.read_bytes() != source.read_bytes()
            ):
                raise ValueError(f"Archive translation source differs: {path}")
        if delivery.analysis.metadata_context:
            text = self._metadata.render(
                self._project, delivery.localized_metadata
            )
            if (plugin / "metadata.txt").read_text("utf-8") != text:
                raise ValueError("Archive translated metadata differs")

    def _generated_modules(self, extracted: set[str]) -> dict[Path, str]:
        resources = self._compile_resources()
        try:
            forms = compile_forms(self._project, extracted)
        except (ValueError, OSError) as error:
            raise BuildError(str(error)) from error
        if conflicts := forms.keys() & resources.keys():
            raise BuildError(f"Form and resource module conflict: {conflicts}")
        return resources | forms

    def _compile_resources(self) -> dict[Path, str]:
        settings = self._project.qgsmith_settings.get("resources", {})
        if not isinstance(settings, dict):
            raise BuildError("resources must be a table")
        patterns = settings.get("qrc-files", [])
        if not isinstance(patterns, list) or not all(
            isinstance(pattern, str) and pattern for pattern in patterns
        ):
            raise BuildError("resources.qrc-files must be a list of paths")
        prefix = settings.get("target-prefix", "")
        suffix = settings.get("target-suffix", "")
        modules = {}
        for pattern in patterns:
            paths = sorted(self._project.root.glob(pattern))
            if not paths:
                raise BuildError(f"No resource file matches {pattern}")
            for path in paths:
                relative = path.relative_to(self._project.source_root)
                name = f"{prefix}{path.stem}{suffix}.py"
                target = Path(self._project.name) / relative.with_name(name)
                modules[target] = self._resource_module(path)
        return modules

    def _resource_module(self, path: Path) -> str:
        command = ["rcc", "-g", "python", "--compress-algo", "zlib", str(path)]
        code = self._run(command, "rcc")
        code, count = re.subn(
            r"^from (?:PySide[26]|PyQt[56]) import QtCore$",
            "from qgis.PyQt import QtCore",
            code,
            flags=re.MULTILINE,
        )
        if count != 1:
            raise BuildError(f"Unexpected rcc Python output for {path}")
        return code

    def _create_mapping(self) -> dict[Path, Path]:
        result: dict[Path, Path] = {}
        result.update(self._create_sources_mapping())
        result.update(self._create_data_mapping())
        result.update(self._create_readme_mapping())
        result.update(self._create_license_mapping())
        return result

    def _create_sources_mapping(self) -> dict[Path, Path]:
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
        plugin_root = Path(self._project.name)
        result: dict[Path, Path] = {}
        for package, patterns in settings.items():
            if not isinstance(package, str) or not isinstance(patterns, list):
                continue
            base, package_path = self._package_paths(package)
            for pattern in patterns:
                for path in package_path.rglob(str(pattern)):
                    if path.is_file():
                        target = plugin_root / path.relative_to(base)
                        result[path.absolute()] = target
        return result

    def _package_paths(self, package: str) -> tuple[Path, Path]:
        root = self._project.source_root
        parts = package.split(".")
        if parts[0] == root.name:
            # A distinct Python package keeps its name inside the plugin.
            if root.name != self._project.name:
                return root.parent, root.joinpath(*parts[1:])
            parts = parts[1:]
        return root, root.joinpath(*parts)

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
            license_path.absolute(): Path(self._project.name)
            / license_path.name
        }

    def _exclude_paths(self) -> set[Path]:
        patterns = self._project.qgsmith_settings.get("exclude-files", [])
        if not isinstance(patterns, list):
            return set()
        patterns = [
            pattern for pattern in patterns if isinstance(pattern, str)
        ]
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

    @staticmethod
    def _run(command: list[str], tool: str) -> str:
        try:
            return subprocess.run(
                command,
                check=True,
                capture_output=True,
                text=True,
            ).stdout
        except FileNotFoundError as error:
            raise BuildError(
                f"{tool} is not available on PATH; install Qt tools or "
                "disable the corresponding build step"
            ) from error
        except subprocess.CalledProcessError as error:
            raise BuildError(
                f"{tool} failed: "
                f"{error.stderr.strip() or error.stdout.strip()}"
            ) from error
