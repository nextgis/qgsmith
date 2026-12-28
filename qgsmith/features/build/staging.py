import re
from dataclasses import dataclass
from pathlib import Path

from qgsmith.features.forms.compiler import compile_forms
from qgsmith.features.i18n.compilation.compiler import (
    Artifact,
    Delivery,
    bundle,
    compile_project,
)
from qgsmith.features.i18n.model import Analysis, Location
from qgsmith.features.project.context import ProjectContext
from qgsmith.features.project.paths import contained_path, reject_python_cache

from .destination import check_destination, check_package_destination
from .publication import BuildPublication


def stage_forms(project: ProjectContext) -> list[Path]:
    """Publish configured forms and return their project-relative paths."""
    root = project.output_directory("build", "build")
    package = root / project.package_name
    check_package_destination(project, package, label="Form")
    files = {
        path: code.encode() for path, code in compile_forms(project).items()
    }
    if files:
        publication = BuildPublication(project, root)
        with publication.locked():
            publication.publish(files)
    return [(root / path).relative_to(project.root) for path in files]


@dataclass(frozen=True)
class StagedDelivery:
    """Keep the output directory and compilation selection consistent.

    Check every output before creating directories. Only flat projects may
    stage below the source root, and only under their build directory.
    """

    project: ProjectContext
    output: Path | None
    domains: list[str] | None
    languages: list[str] | None

    def compile(self, tool: str) -> tuple[Path, list[Artifact]]:
        """Publish the manifest and verified QMs with per-file atomicity."""
        destination = self._destination()
        artifacts = compile_project(
            self.project, tool, domain=self.domains, language=self.languages
        )
        build = self.project.output_directory("build", "build")
        package = build / self.project.package_name
        if destination == package:
            publication = BuildPublication(self.project, build)
            prefix = destination.relative_to(build)
        else:
            publication = BuildPublication(
                self.project, destination, standalone=True
            )
            prefix = Path()
        files = bundle(artifacts)
        for name in files:
            self._check_file(destination, name)
        with publication.locked():
            publication.publish(
                {prefix / name: data for name, data in files.items()}
            )
        return destination.relative_to(self.project.root), artifacts

    def _destination(self) -> Path:
        root = self.project.root
        build = self.project.output_directory("build", "build")
        path = (
            self.output or build.relative_to(root) / self.project.package_name
        )
        if self.domains or self.languages:
            if any(
                not re.fullmatch(r"[A-Za-z0-9_-]+", name)
                for name in self.domains or []
            ):
                raise ValueError("Invalid domain")
            path = (
                path
                / "selections"
                / ("+".join(sorted(set(self.domains or []))) or "@all")
                / ("+".join(sorted(set(self.languages or []))) or "@all")
            )
        destination = self.project.root / path
        contained_path(self.project.root, destination)
        if path.is_absolute() or destination.resolve() != destination:
            raise ValueError("Choose a project-relative staging directory")
        check_destination(destination)
        self._check_sources(destination)
        return destination

    def _check_file(self, destination: Path, name: Path) -> None:
        path = destination / name
        root = self.project.root
        reject_python_cache(path)
        contained_path(root, path)
        if path.resolve() != path or not path.is_relative_to(destination):
            raise ValueError(f"Unsafe output path: {path}")
        self._check_sources(path)

    def _check_sources(self, path: Path) -> None:
        root = self.project.root
        source = self.project.source_root
        build = self.project.output_directory("build", "build")
        flat_build = source == root and path.is_relative_to(
            build / self.project.name
        )
        if path.is_relative_to(source) and not flat_build:
            raise ValueError(
                f"Choose a staging directory outside plugin sources: {path}"
            )


def check_release(project: ProjectContext, result: Analysis) -> None:
    """Record release compilation errors on a complete analysis."""
    if result.complete:
        try:
            Delivery.prepare(result).compile(project, release=True)
            compile_forms(project, result.forms)
        except (ValueError, OSError, SyntaxError) as error:
            result.issue(
                "I18N013",
                Location("pyproject.toml"),
                str(error),
                "Check release coverage, original ID texts and Qt tools.",
            )
