# SPDX-License-Identifier: GPL-2.0-or-later

import re
from collections.abc import Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path

from qgsmith.features.forms.compiler import (
    compile_targets,
    forms_compile,
    read_form,
)
from qgsmith.features.i18n.catalogs.project import analyze
from qgsmith.features.i18n.compilation.compiler import (
    Artifact,
    QtToolchain,
    analyze_delivery,
    bundle,
)
from qgsmith.features.project.context import ProjectContext
from qgsmith.features.project.metadata import metadata_files
from qgsmith.features.project.paths import contained_path, reject_python_cache
from qgsmith.features.resources.compiler import Collection

from ._generation import Generation, GeneratorInputs
from .builder import PluginBuilder
from .destination import check_destination, check_package_destination
from .publication import BuildPublication


def stage_forms(
    project: ProjectContext, selected: Sequence[Path] = ()
) -> list[Path]:
    """Publish configured forms and return their project-relative paths."""
    return ComponentBuild(project).run("forms", selected, write=True)


@dataclass(frozen=True)
class ComponentBuild:
    """Inspect, verify or publish the shared build's Qt components only."""

    project: ProjectContext

    def run(
        self,
        component: str,
        selected: Sequence[Path] = (),
        *,
        write: bool = False,
    ) -> list[Path]:
        project = self.project
        root = project.output_directory("build", "build")
        name = Path(project.package_name)
        check_package_destination(
            project, root / name, label=component.title()
        )
        builder = PluginBuilder(project)
        mapping, _, forms, resources = builder.component_targets(root)
        inputs = builder.component_inputs(mapping, forms, resources)
        selected_forms, selected_resources = self._select(
            component, forms, resources, selected
        )
        publication = BuildPublication(project, root)
        targets = (
            [name / path for path, _ in selected_forms]
            if component == "forms"
            else [name / item.target for item in selected_resources]
        )
        if not targets:
            return []
        copy_forms = component == "forms" and not forms_compile(project)
        extracted = set()
        runtime = {}
        if component == "forms" and not copy_forms:
            extracted, translation_inputs = self._form_analysis(root)
            inputs.update(translation_inputs)
            if write:
                runtime = self._form_inputs(builder, selected_forms)
                inputs.update(
                    path for paths in runtime.values() for path in paths
                )
        publication.check_inputs(inputs)
        reuse = write and publication.has_state()
        generation = (
            Generation(project, publication, reuse=reuse)
            if write and not copy_forms
            else None
        )
        with publication.locked() if reuse else nullcontext():
            publication.check_targets(targets, inputs)
            if generation is not None:
                generation.check_targets(set(targets), inputs)
            if copy_forms:
                payload = {
                    name / path: read_form(source)
                    for path, source in selected_forms
                }
            else:
                modules = self._compile(
                    builder,
                    component,
                    selected_forms,
                    resources,
                    selected_resources,
                    extracted,
                    runtime,
                    generation,
                )
                payload = {
                    path: code.encode() for path, code in modules.items()
                }
            if write:
                with nullcontext() if reuse else publication.locked():
                    if generation is not None:
                        generation.verify_inputs()
                    publication.publish(
                        payload,
                        inputs=inputs,
                        fingerprints=(
                            generation.fingerprints if generation else None
                        ),
                    )
        return [(root / path).relative_to(project.root) for path in payload]

    def _compile(
        self,
        builder: PluginBuilder,
        component: str,
        forms: list[tuple[Path, Path]],
        resources: list[Collection],
        selected_resources: list[Collection],
        extracted: set[str],
        runtime: dict[Path, set[Path]],
        generation: Generation | None,
    ) -> dict[Path, str]:
        if component == "forms":
            if generation is None:
                return compile_targets(
                    self.project, forms, extracted, resources=resources
                )
            return builder.compile_forms(
                forms, resources, extracted, generation, runtime
            )
        name = Path(self.project.package_name)
        return {
            name / item.target: builder.compile_resource(item, generation)
            for item in selected_resources
        }

    def _form_analysis(self, root: Path) -> tuple[set[str], set[Path]]:
        analysis = analyze(self.project, output=root)
        if not analysis.complete:
            raise ValueError(analysis.errors())
        return analysis.forms, analysis.inputs

    @staticmethod
    def _form_inputs(
        builder: PluginBuilder, forms: list[tuple[Path, Path]]
    ) -> dict[Path, set[Path]]:
        return {
            form: builder.form_runtime(form) | builder.form_references(form)
            for _, form in forms
        }

    def inventory(
        self, component: str, selected: Sequence[Path] = ()
    ) -> list[dict]:
        project = self.project
        root = project.output_directory("build", "build")
        check_package_destination(
            project, root / project.package_name, label=component.title()
        )
        builder = PluginBuilder(project)
        _, _, forms, resources = builder.component_targets(root)
        forms, display_resources = self._select(
            component, forms, resources, selected
        )
        publication = BuildPublication(project, root)
        generation = Generation(project, publication, reuse=False)
        if component == "forms":
            if not forms:
                return []
            if not forms_compile(project):
                return [
                    self._copied_form_row(path, form, publication)
                    for path, form in forms
                ]
            extracted, _ = self._form_analysis(root)
            runtime = self._form_inputs(builder, forms)
            return [
                self._row(
                    path,
                    form.relative_to(project.root).as_posix(),
                    builder.form_fingerprint(
                        form, resources, extracted, runtime[form]
                    ),
                    publication,
                    generation,
                )
                for path, form in forms
            ]
        return [
            self._resource_row(item, builder, publication, generation)
            for item in display_resources
        ]

    @staticmethod
    def _select(
        component: str,
        forms: list[tuple[Path, Path]],
        resources: list[Collection],
        selected: Sequence[Path],
    ) -> tuple[list[tuple[Path, Path]], list[Collection]]:
        if not selected:
            return forms, resources
        selected_forms = [item for item in forms if item[1] in selected]
        selected_resources = [
            item for item in resources if item.qrc in selected
        ]
        candidates = (
            {path for _, path in selected_forms}
            if component == "forms"
            else {item.qrc for item in selected_resources}
        )
        if missing := set(selected) - candidates:
            paths = ", ".join(map(str, sorted(missing)))
            raise ValueError(f"Not a configured {component} input: {paths}")
        return selected_forms, selected_resources

    def _row(
        self,
        path: Path,
        source: str,
        fingerprint: GeneratorInputs,
        publication: BuildPublication,
        generation: Generation,
    ) -> dict:
        target = Path(self.project.package_name) / path
        return {
            "source": source,
            "target": str(
                (publication.root / target).relative_to(self.project.root)
            ),
            "status": generation.status(target, **fingerprint),
        }

    def _copied_form_row(
        self, path: Path, source: Path, publication: BuildPublication
    ) -> dict:
        target = Path(self.project.package_name) / path
        return {
            "source": source.relative_to(self.project.root).as_posix(),
            "target": str(
                (publication.root / target).relative_to(self.project.root)
            ),
            "status": publication.target_status(
                target, None, expected=source.read_bytes()
            ),
        }

    def _resource_row(
        self,
        item: Collection,
        builder: PluginBuilder,
        publication: BuildPublication,
        generation: Generation,
    ) -> dict:
        entries = [
            {
                "source": self._display_path(entry.source),
                "qtPath": entry.qt_path,
                "size": entry.source.stat().st_size,
            }
            for entry in item.entries
        ]
        row = self._row(
            item.target,
            item.origin,
            builder.resource_fingerprint(item),
            publication,
            generation,
        )
        return {
            **row,
            "kind": "qrc" if item.qrc is not None else "toml",
            "entries": entries,
            "size": sum(entry["size"] for entry in entries),
        }

    def _display_path(self, path: Path) -> str:
        return (
            path.relative_to(self.project.root).as_posix()
            if path.is_relative_to(self.project.root)
            else str(path)
        )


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
        build = self.project.output_directory("build", "build")
        delivery = analyze_delivery(self.project, output=build)
        package = build / self.project.package_name
        if destination == package:
            publication = BuildPublication(self.project, build)
            prefix = destination.relative_to(build)
        else:
            publication = BuildPublication(
                self.project, destination, standalone=True
            )
            prefix = Path()
        inputs = delivery.analysis.inputs | metadata_files(self.project)
        publication.check_inputs(inputs)
        has_state = publication.has_state()
        generation = Generation(self.project, publication, reuse=has_state)

        def generate(path: Path, data: bytes, qt: QtToolchain) -> bytes:
            self._check_file(destination, path)
            return generation.binary(
                prefix / path,
                lambda: qt.compile(data),
                **PluginBuilder.qm_fingerprint(inputs, data, qt),
            )

        with publication.locked() if has_state else nullcontext():
            generation.check_targets({prefix / "i18n/catalogs.json"}, inputs)
            artifacts = delivery.artifacts(
                self.project,
                tool,
                domain=self.domains,
                language=self.languages,
                generate=generate,
            )
            files = bundle(artifacts)
            for name in files:
                self._check_file(destination, name)
            with nullcontext() if has_state else publication.locked():
                generation.verify_inputs()
                publication.publish(
                    {prefix / name: data for name, data in files.items()},
                    inputs=inputs,
                    fingerprints=generation.fingerprints,
                )
        return (
            destination.relative_to(self.project.root)
            if destination.is_relative_to(self.project.root)
            else destination
        ), artifacts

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
        if not path.is_absolute():
            contained_path(self.project.root, destination)
        if destination.resolve() != destination:
            raise ValueError(
                "Choose a staging directory without symlinks or '..'"
            )
        check_destination(destination)
        self._check_sources(destination)
        return destination

    def _check_file(self, destination: Path, name: Path) -> None:
        path = destination / name
        reject_python_cache(path)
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
