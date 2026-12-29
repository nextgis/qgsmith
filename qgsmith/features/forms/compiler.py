# SPDX-License-Identifier: GPL-2.0-or-later

import keyword
import logging
from fnmatch import fnmatchcase
from pathlib import Path
from xml.etree import ElementTree as ET

from qgsmith.features.i18n.config import domain_for, project_config
from qgsmith.features.i18n.setup import FILES, RECEIPT, RuntimeReceipt
from qgsmith.features.i18n.xml import DesignerForm
from qgsmith.features.project.context import ProjectContext
from qgsmith.features.project.modules import ModuleLayout
from qgsmith.features.project.paths import matches, relative_path
from qgsmith.features.project.targets import TargetIndex
from qgsmith.features.resources.compiler import Collection, collections

from .generator import FormCode, generate, prepare, qt5_form

_RESOURCE_PROPERTIES = {
    "pixmap",
    "iconset",
    "normaloff",
    "normalon",
    "disabledoff",
    "disabledon",
    "activeoff",
    "activeon",
    "selectedoff",
    "selectedon",
}


def runtime_import(project: ProjectContext, form: Path, target: Path) -> str:
    directory, configured = runtime_directory(project, form)
    receipt = directory / RECEIPT
    if not receipt.is_file():
        raise ValueError(f"Run qgsmith i18n setup for {directory}")
    RuntimeReceipt.verified(
        directory,
        receipt.read_bytes(),
        {n: (directory / n).read_bytes() for n in FILES},
    )
    package = directory.name if configured else project.name
    if not package.isidentifier() or keyword.iskeyword(package):
        raise ValueError(f"Invalid runtime package: {package}")
    if not configured:
        return f"{project.name}.i18n"
    package_path = directory.relative_to(project.source_root)
    return "." * len(target.parts) + ".".join(package_path.parts)


def runtime_directory(
    project: ProjectContext, form: Path
) -> tuple[Path, bool]:
    """Return the ID runtime directory and whether it is explicitly set."""
    domains = project_config(project).domains
    owner = domain_for(form.relative_to(project.root).as_posix(), domains)
    if owner is None and "" not in domains:
        raise ValueError("ID form has no translation domain")
    configured = domains[owner or ""].runtime
    root = project.source_root
    directory = project.root / configured if configured else root / "i18n"
    if directory.resolve() != directory or not directory.is_relative_to(root):
        raise ValueError("Invalid runtime directory")
    return directory, bool(configured)


def compile_form(
    project: ProjectContext,
    form: Path,
    tool: str,
    extracted: set[str] | None = None,
    *,
    target: Path,
    resources: list[Collection],
) -> str:
    try:
        data, ids = prepare(form.read_bytes())
        resource_imports = _resource_imports(form, target, data, resources)
        if (
            ids
            and extracted is not None
            and form.relative_to(project.root).as_posix() not in extracted
        ):
            raise ValueError("ID form excluded from translation extraction")
        runtime = runtime_import(project, form, target) if ids else None
        return FormCode(ids).render(
            generate(data, tool), runtime, form.name, resource_imports
        )
    except (OSError, ValueError, SyntaxError, ET.ParseError) as error:
        raise ValueError(f"{form}: {error}") from error


class FormRules:
    """Resolve project-relative overrides only for declared Designer inputs."""

    def __init__(self, project: ProjectContext):
        self.project = project
        self.settings = project.settings("forms")
        if not isinstance(self.settings.get("fix-ui", False), bool):
            raise ValueError("forms.fix-ui must be a boolean")
        self.compile = self.settings.get("compile", True)
        if not isinstance(self.compile, bool):
            raise ValueError("forms.compile must be a boolean")
        self.layout = self._layout({})

    def _layout(self, options: dict) -> ModuleLayout:
        compile_ui = options.get("compile", self.compile)
        if not isinstance(compile_ui, bool):
            raise ValueError("forms.overrides.compile must be a boolean")
        settings = self.settings.copy()
        copy_template = str(settings.get("filename", "")).endswith(".ui")
        if (
            not compile_ui
            and self.settings.get("overrides")
            and not copy_template
        ):
            settings.pop("output", None)
            settings.pop("filename", None)
            options = {"compile": False}
        elif compile_ui and not self.compile and copy_template:
            settings.pop("filename", None)
            settings.pop("output", None)
        settings.update(options)
        if compile_ui:
            return ModuleLayout(
                self.project, "forms", "ui_{stem}.py", settings=settings
            )
        return ModuleLayout(
            self.project, "forms", "{stem}.ui", suffix=".ui", settings=settings
        )

    def targets(
        self, inputs: list[Path], *, warn: bool
    ) -> list[tuple[Path, Path]]:
        overrides = self.settings.get("overrides", {})
        if not isinstance(overrides, dict):
            raise ValueError("forms.overrides must be a table")
        rules = {}
        for pattern, options in sorted(overrides.items()):
            matched = self._matching(inputs, pattern, options)
            if not matched and warn:
                logging.getLogger(__name__).warning(
                    "Unused forms.overrides rule: %s", pattern
                )
            for form in sorted(matched):
                self._merge(rules.setdefault(form, {}), pattern, options, form)
        result = []
        for form in inputs:
            options = {k: v for k, (v, _) in rules.get(form, {}).items()}
            layout = self._layout(options) if options else self.layout
            result.append((layout.target(form.stem, form), form))
        return result

    def _matching(
        self, inputs: list[Path], pattern: str, options: dict
    ) -> list[Path]:
        allowed = {"compile", "filename", "output"}
        if not isinstance(options, dict) or options.keys() - allowed:
            raise ValueError(f"Invalid forms.overrides rule: {pattern}")
        mask = relative_path(pattern, "forms.overrides").parts
        if not mask or any("**" in p and p != "**" for p in mask):
            raise ValueError(f"Invalid forms.overrides pattern: {pattern}")
        return [
            form
            for form in inputs
            if self._matches(form.relative_to(self.project.root).parts, mask)
        ]

    @staticmethod
    def _matches(parts: tuple[str, ...], mask: tuple[str, ...]) -> bool:
        """Match path segments without walking undeclared directories."""
        positions = {0}
        for token in mask:
            if not positions:
                return False
            if token == "**":
                positions = set(range(min(positions), len(parts) + 1))
            else:
                positions = {
                    i + 1
                    for i in positions
                    if i < len(parts) and fnmatchcase(parts[i], token)
                }
        return len(parts) in positions

    @staticmethod
    def _merge(rule: dict, pattern: str, options: dict, form: Path) -> None:
        for key, value in options.items():
            previous, origin = rule.setdefault(key, (value, pattern))
            if previous != value or type(previous) is not type(value):
                raise ValueError(
                    f"Conflicting forms.overrides.{key} for {form}: "
                    f"{origin} and {pattern}"
                )


def form_targets(
    project: ProjectContext, output: Path | None = None, *, warn: bool = True
) -> list[tuple[Path, Path]]:
    """Return package-relative targets and configured Designer inputs."""
    rules = FormRules(project)
    package = output / project.package_name if output is not None else None

    def ignored(path: Path) -> bool:
        return (
            package is not None
            and package != project.source_root
            and (
                path.is_relative_to(package)
                or path.resolve().is_relative_to(package)
            )
        )

    return rules.targets(
        rules.layout.inputs(
            ".ui",
            "form",
            ignored=ignored,
            allow_empty_globs=not rules.compile,
        ),
        warn=warn,
    )


def read_form(project: ProjectContext, form: Path) -> bytes:
    """Return runtime delivery bytes without rewriting the Designer input."""
    try:
        data = form.read_bytes()
        if not DesignerForm(data).context.strip():
            raise ValueError("Expected a Qt Designer form with a class")
        return (
            qt5_form(data) if project.settings("forms").get("fix-ui") else data
        )
    except (ValueError, ET.ParseError) as error:
        raise ValueError(f"{form}: {error}") from error


def compile_forms(
    project: ProjectContext, extracted: set[str] | None = None
) -> dict[Path, str]:
    """Check configured targets and return Python output when enabled."""
    targets = form_targets(project)
    target_index = TargetIndex()
    exclusions = project.source_exclusions()
    for path, form in targets:
        source = project.source_root / path
        relative = source.relative_to(project.root).as_posix()
        if path.suffix == ".ui":
            read_form(project, form)
        elif source.is_symlink() or (
            source.exists() and not matches(relative, exclusions)
        ):
            target_index.add(path, str(source))
        target_index.add(path, str(form))
    targets = [item for item in targets if item[0].suffix == ".py"]
    if not targets:
        return {}
    resources = collections(project) if targets else []
    for resource in resources:
        target_index.add(resource.target, resource.origin)
    return compile_targets(project, targets, extracted, resources=resources)


def compile_targets(
    project: ProjectContext,
    targets: list[tuple[Path, Path]],
    extracted: set[str] | None = None,
    *,
    resources: list[Collection],
) -> dict[Path, str]:
    """Compile planned forms into paths relative to the build directory."""
    tool = form_compiler(project)
    return {
        Path(project.name) / path: compile_form(
            project, form, tool, extracted, target=path, resources=resources
        )
        for path, form in targets
    }


def form_compiler(project: ProjectContext) -> str:
    """Return the configured Designer compiler command."""
    tool = project.settings("forms").get("compiler", "pyuic6")
    if tool not in ("pyuic5", "pyuic6"):
        raise ValueError("Expected forms.compiler = pyuic5 or pyuic6")
    return tool


def _resource_imports(
    form: Path,
    target: Path,
    data: bytes,
    resources: list[Collection],
) -> list[tuple[str, str]]:
    root = ET.fromstring(data)
    paths = {
        (form.parent / node.attrib["location"]).resolve()
        for node in root.findall("resources/include")
        if node.get("location")
    }
    available = {
        resource.qrc: resource for resource in resources if resource.qrc
    }
    imports = []
    for path in sorted(paths):
        if not path.is_file():
            raise ValueError(f"Missing Qt resource referenced by form: {path}")
        resource = available.get(path)
        if resource is None:
            continue  # An explicit Python module may register this collection.
        module = resource.target.with_suffix("")
        directory = "." * len(target.parts) + ".".join(module.parent.parts)
        imports.append(
            (f"{path.stem}_rc", f"from {directory} import {module.name}")
        )
    # Forms without includes may rely on QGIS resources, and unmanaged QRCs
    # may be registered separately. Check only a declared, managed set.
    if paths and paths <= available.keys():
        known = {
            entry.qt_path
            for resource in resources
            for entry in resource.entries
        }
        _check_virtual_paths(root, known)
    return imports


def _check_virtual_paths(root: ET.Element, known: set[str]) -> None:
    for node in root.iter():
        if node.tag not in _RESOURCE_PROPERTIES:
            continue
        value = (node.text or "").strip()
        if value.startswith(":/") and value not in known:
            raise ValueError(f"Unknown Qt resource path: {value}")
