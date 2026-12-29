# SPDX-License-Identifier: GPL-2.0-or-later

import keyword
from pathlib import Path
from xml.etree import ElementTree as ET

from qgsmith.features.i18n.config import domain_for, project_config
from qgsmith.features.i18n.setup import FILES, RECEIPT, RuntimeReceipt
from qgsmith.features.i18n.xml import DesignerForm
from qgsmith.features.project.context import ProjectContext
from qgsmith.features.project.modules import ModuleLayout
from qgsmith.features.project.targets import TargetIndex
from qgsmith.features.resources.compiler import Collection, collections

from .generator import FormCode, generate, prepare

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


def forms_compile(project: ProjectContext) -> bool:
    """Return whether configured forms generate Python instead of copying."""
    compile_enabled = project.settings("forms").get("compile", True)
    if not isinstance(compile_enabled, bool):
        raise ValueError("forms.compile must be a boolean")
    return compile_enabled


def form_targets(
    project: ProjectContext, output: Path | None = None
) -> list[tuple[Path, Path]]:
    """Return package-relative targets and configured Designer inputs."""
    compile_enabled = forms_compile(project)
    layout = (
        ModuleLayout(project, "forms", "ui_{stem}.py")
        if compile_enabled
        else ModuleLayout(project, "forms", "{stem}.ui", suffix=".ui")
    )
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

    return [
        (layout.target(form.stem, form), form)
        for form in layout.inputs(
            ".ui",
            "form",
            ignored=ignored,
            allow_empty_globs=not compile_enabled,
        )
    ]


def read_form(form: Path) -> bytes:
    """Validate a Designer file and return its original, unprocessed bytes."""
    try:
        data = form.read_bytes()
        if not DesignerForm(data).context.strip():
            raise ValueError("Expected a Qt Designer form with a class")
        return data
    except (ValueError, ET.ParseError) as error:
        raise ValueError(f"{form}: {error}") from error


def compile_forms(
    project: ProjectContext, extracted: set[str] | None = None
) -> dict[Path, str]:
    """Check configured targets and return Python output when enabled."""
    compile_enabled = forms_compile(project)
    targets = form_targets(project)
    target_index = TargetIndex()
    for path, form in targets:
        source = project.source_root / path
        if compile_enabled and (source.exists() or source.is_symlink()):
            target_index.add(path, str(source))
        target_index.add(path, str(form))
    if not compile_enabled:
        for _, form in targets:
            read_form(form)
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
