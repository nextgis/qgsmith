# SPDX-License-Identifier: GPL-2.0-or-later

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree

from qgsmith.features.forms.compiler import (
    compile_targets,
    form_targets,
    read_form,
)
from qgsmith.features.forms.generator import qt5_form
from qgsmith.features.i18n.catalogs.project import analyze
from qgsmith.features.i18n.compilation.compiler import Delivery
from qgsmith.features.i18n.model import Analysis
from qgsmith.features.package.packager import PackError, PluginPackager
from qgsmith.features.project.context import ProjectContext
from qgsmith.features.project.metadata import MetadataError
from qgsmith.features.project.targets import TargetIndex
from qgsmith.features.resources.compiler import Collection, collections

from .builder import PluginBuilder
from .destination import check_package_destination
from .metadata import MetadataRenderer
from .publication import BuildPublication
from .versions import qgis_bounds

_CHECK_ERRORS = (
    ValueError,
    OSError,
    SyntaxError,
    MetadataError,
    PackError,
    ElementTree.ParseError,
)


@dataclass(frozen=True)
class Finding:
    level: str
    reason: str


@dataclass
class ComponentCheck:
    """Result and diagnostics for one independent preflight component."""

    name: str
    findings: list[Finding] = field(default_factory=list)
    skipped: bool = False

    @property
    def failed(self) -> bool:
        return any(finding.level == "error" for finding in self.findings)

    @property
    def status(self) -> str:
        if self.failed:
            return "failed"
        if self.skipped:
            return "skipped"
        return "warning" if self.findings else "passed"

    def report(self, reason: str, *, warning: bool = False) -> None:
        self.findings.append(
            Finding("warning" if warning else "error", reason)
        )

    def skip(self, reason: str) -> None:
        self.skipped = True
        self.findings.append(Finding("info", reason))

    @contextmanager
    def capture(self) -> Iterator[None]:
        try:
            yield
        except _CHECK_ERRORS as error:
            self.report(str(error))


class ProjectCheck:
    """Preflight the default package without publishing build outputs."""

    def __init__(self, project: ProjectContext, *, strict: bool = False):
        self._project = project
        self._builder = PluginBuilder(project)
        self._strict = strict

    def run(
        self, progress: Callable[[str], AbstractContextManager] | None = None
    ) -> list[ComponentCheck]:
        """Continue independent checks after an expected failure."""
        stage = progress or (lambda _: nullcontext())
        (
            config,
            structure,
            metadata,
            python,
            forms_check,
            resources_check,
            translations,
        ) = checks()
        project = self._project
        output = None
        packager = PluginPackager(project)
        archive = None
        with stage("Checking project configuration"), config.capture():
            output = project.output_directory("build", "build")
            check_package_destination(
                project, output / project.package_name, label="Build"
            )
            _check_directory_chain(output / project.package_name, "Build")
            archive = packager.archive_target()
            _check_directory_chain(archive.parent, "Archive")
            if archive.exists() and not archive.is_file():
                raise ValueError(f"Archive target is not a file: {archive}")
        mapping = None
        index = TargetIndex()
        with stage("Checking package structure"), structure.capture():
            mapping, index = self._builder.source_targets(output)
            index.add(
                Path(project.package_name) / "metadata.txt",
                "generated QGIS metadata",
            )
            self._builder.check_entrypoint(mapping)
        with stage("Checking Python syntax"):
            self._python(mapping, python)
        with stage("Checking resources"):
            resources = self._resources(output, index, resources_check)
        with stage("Checking translations"):
            analysis, delivery, qm_targets = self._translations(
                output, index, translations
            )
        with stage("Checking metadata"), metadata.capture():
            MetadataRenderer().render(
                project,
                delivery.localized_metadata if delivery else None,
                strict=self._strict,
                warn=lambda reason: metadata.report(reason, warning=True),
            )
        with stage("Checking forms"):
            forms = self._forms(
                output, index, resources, analysis, forms_check
            )
        if mapping is not None:
            with structure.capture():
                try:
                    inputs = self._builder.component_inputs(
                        mapping, forms, resources or []
                    )
                except MetadataError as error:
                    if not metadata.failed:
                        metadata.report(str(error))
                    inputs = set(mapping.values())
                inputs.update(analysis.inputs)
                if archive is not None:
                    packager.check_inputs(archive, frozenset(inputs))
                if not config.failed:
                    assert output is not None
                    package = Path(project.package_name)
                    targets = dict.fromkeys(
                        (
                            *mapping,
                            package / "metadata.txt",
                            *(package / path for path, _ in forms),
                            *(
                                package / item.target
                                for item in resources or []
                            ),
                            *qm_targets,
                        )
                    )
                    BuildPublication(project, output).check_targets(
                        list(targets), inputs
                    )
        return [
            config,
            structure,
            metadata,
            python,
            forms_check,
            resources_check,
            translations,
        ]

    def _python(
        self, mapping: dict[Path, Path] | None, check: ComponentCheck
    ) -> None:
        if mapping is None:
            check.skip("Package sources could not be planned")
            return
        for path, source in mapping.items():
            if path.suffix == ".py":
                with check.capture():
                    compile(
                        source.read_bytes(),
                        str(source),
                        "exec",
                        dont_inherit=True,
                    )

    def _resources(
        self, output: Path | None, index: TargetIndex, check: ComponentCheck
    ) -> list[Collection] | None:
        with check.capture():
            resources = collections(self._project)
            root = Path(self._project.package_name)
            if output is not None:
                self._builder.check_resource_inputs(output / root, resources)
            for resource in resources:
                with check.capture():
                    index.add(root / resource.target, resource.origin)
                    resource.compile()
            return resources
        return None

    def _forms(
        self,
        output: Path | None,
        index: TargetIndex,
        resources: list[Collection] | None,
        analysis: Analysis,
        check: ComponentCheck,
    ) -> list[tuple[Path, Path]]:
        project = self._project
        forms = []
        with check.capture():
            forms = form_targets(project, output)
            root = Path(project.package_name)
            for path, source in forms:
                index.add(
                    root / path, str(source), repeat=path.suffix == ".ui"
                )
        if check.failed:
            return forms
        for path, source in forms:
            if path.suffix == ".ui":
                with check.capture():
                    self._runtime_form(source, check)
        compiled_forms = [item for item in forms if item[0].suffix == ".py"]
        if not compiled_forms:
            return forms
        if resources is None:
            check.skip("Resource references could not be fully verified")
        with check.capture():
            compile_targets(
                project,
                compiled_forms,
                analysis.forms if analysis.complete else None,
                resources=resources or [],
            )
        return forms

    def _runtime_form(self, source: Path, check: ComponentCheck) -> None:
        data = read_form(self._project, source)
        spec = self._project.qgsmith_settings.get("requires-qgis", "")
        if spec and int(qgis_bounds(spec)[0].split(".")[0]) >= 4:
            return
        if qt5_form(data) != data:
            check.report(
                f"{source}: scoped Qt enums may fail to load with PyQt5; "
                "set forms.fix-ui = true to adapt packaged forms",
                warning=True,
            )

    def _translations(
        self, output: Path | None, index: TargetIndex, check: ComponentCheck
    ) -> tuple[Analysis, Delivery | None, list[Path]]:
        project = self._project
        analysis = analyze(project, catalog_action="compare", output=output)
        if self._strict:
            analysis.check_current()
        for item in analysis.diagnostics:
            check.report(
                str(item), warning=item.level == "warning" and not self._strict
            )
        delivery = None
        files = {}
        if not check.failed:
            with check.capture():
                delivery = Delivery.prepare(analysis)
                root = Path(project.package_name)
                files = {
                    root / path: data
                    for path, data in delivery.compile(
                        project, release=True
                    ).items()
                }
                for path, origin in delivery.output_origins(
                    project, files
                ).items():
                    index.add(path, origin)
        return analysis, delivery, list(files)


def _check_directory_chain(directory: Path, label: str) -> None:
    for path in (directory, *directory.parents):
        if path.exists() and not path.is_dir():
            raise ValueError(f"{label} output is not a directory: {path}")


def checks() -> list[ComponentCheck]:
    """Create the ordered summary, including components blocked by config."""
    return [
        ComponentCheck(name)
        for name in (
            "configuration",
            "structure",
            "metadata",
            "python",
            "forms",
            "resources",
            "translations",
        )
    ]
