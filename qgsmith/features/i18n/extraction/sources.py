# SPDX-License-Identifier: GPL-2.0-or-later

"""Index plugin sources without opening translation catalogs."""

import io
import os
import tokenize
from pathlib import Path

from qgsmith.features.project.context import ProjectContext
from qgsmith.features.project.metadata import (
    TEXT_FIELDS,
    original_fields,
)
from qgsmith.features.project.paths import contained_path, matches

from .._inputs import INPUT_ERRORS
from ..config import Configuration, domain_for
from ..model import Analysis, Location, Message
from ..setup import FILES, RECEIPT, RuntimeReceipt
from ..xml import DesignerForm
from .python import ID_MARKERS, MARKERS, Analyzer
from .symbols import Index


class SourceIndex:
    """Discover forms, runtime bindings and modules for a project scan.

    Resolve symbols and validate IDs across the entire plugin before filtering
    the requested domains. Generated resource and form modules are excluded.

    Project-wide ``exclude-files`` uses the build's whole-path matcher on
    project-relative file paths. A literal directory covers its descendants,
    ``*`` can span separators, and ``**/`` can match zero directories. Local
    i18n include/exclude rules add an extraction filter; catalog ``files``
    instead uses rooted filesystem globs with component-wise ``*``.
    """

    _ignored = frozenset(
        {
            ".git",
            ".venv",
            "venv",
            "env",
            "build",
            "dist",
            "__pycache__",
            ".tox",
            ".mypy_cache",
            ".pytest_cache",
            ".ruff_cache",
            ".opencode",
            ".qgsmith",
            "node_modules",
        }
    )

    def __init__(
        self,
        project: ProjectContext,
        config: Configuration,
        *,
        output: Path | None = None,
    ):
        self.project = project
        self.config = config
        self.root = project.root
        self.source = project.source_root
        self.outputs = {
            project.output_directory("build", "build") / project.name,
            output / project.name if output is not None else self.source,
        } - {self.source}
        self.exclude_files = project.source_exclusions() + config.exclude

    def extract(self, result: Analysis, domain: list[str] | None) -> None:
        """Populate the analysis, keeping diagnostics from unreadable files."""
        index = Index()
        paths = self._paths(index, result.inputs)
        result.inputs.update(paths)
        self._assign(result, paths)
        if self.config.metadata_domain is not None:
            self._metadata(result, self.config.metadata_domain)
        forms = {p.name for p in paths if p.suffix == ".ui"}
        for file in paths:
            path = file.relative_to(self.root).as_posix()
            try:
                data = file.read_bytes()
                if file.suffix == ".ui":
                    DesignerForm(data).extract(path, result)
                    result.forms.add(path)
                else:
                    self._python(index, file, path, data, forms)
            except INPUT_ERRORS as error:
                result.failure(path, error)
        try:
            Analyzer(index, result, self.config.rules).run()
        except RecursionError as error:
            result.failure("pyproject.toml", error)
        result.finish()
        if domain:
            result.domains = {
                name: entries
                for name, entries in result.domains.items()
                if name in domain
            }

    def _selected(self, file: Path) -> bool:
        if file.suffix not in (".py", ".ui"):
            return False
        relative = contained_path(self.root, file)
        include = self.config.include
        return not matches(relative, self.exclude_files) and (
            not include or matches(relative, include)
        )

    def _visit(self, folder: Path) -> bool:
        relative = folder.relative_to(self.root).as_posix() + "/"
        if (
            folder in self.outputs
            or folder.name in self._ignored
            or matches(relative, self.config.exclude)
            or self.project.is_build_package(folder)
        ):
            return False
        contained_path(self.root, folder)
        return True

    def _paths(self, index: Index, inputs: set[Path]) -> list[Path]:
        def fail(error: OSError) -> None:
            raise error

        contained_path(self.root, self.source)
        paths = set()
        for directory, folders, files in os.walk(self.source, onerror=fail):
            folder = Path(directory)
            if "pyvenv.cfg" in files:
                folders.clear()
                continue
            if RECEIPT in files:
                inputs.update(self._runtime(index, folder))
                files = [name for name in files if name not in FILES]
            folders[:] = sorted(n for n in folders if self._visit(folder / n))
            candidates = (folder / n for n in sorted(files))
            paths.update(p for p in candidates if self._selected(p))
        return sorted(paths)

    def _metadata(self, result: Analysis, domain: str) -> None:
        context = f"{self.project.name}.metadata"
        result.metadata_context = context
        location = Location("pyproject.toml")
        result.source_domains[location.path] = domain
        fields = original_fields(self.project)
        for key, field in {**TEXT_FIELDS, "keywords": "tags"}.items():
            if field in fields:
                result.add(Message(context, fields[field], key), location)

    def _module(self, file: Path) -> str:
        src = self.root / "src"
        base = src if self.source.is_relative_to(src) else self.root
        parts = file.relative_to(base).with_suffix("").parts
        if self.source == self.root and (self.root / "__init__.py").exists():
            parts = (self.project.name, *parts)
        return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)

    def _python(
        self, index: Index, file: Path, path: str, data: bytes, forms: set[str]
    ) -> None:
        module = self._module(file)
        encoding, _ = tokenize.detect_encoding(io.BytesIO(data).readline)
        text = io.TextIOWrapper(io.BytesIO(data), encoding=encoding).read()
        if "Form implementation generated" in text[:512] and any(
            form in text[:512] for form in forms
        ):
            return
        index.module(module, path, text)

    def _runtime(self, index: Index, directory: Path) -> list[Path]:
        module = self._module(directory / "__init__.py")
        data = {name: (directory / name).read_bytes() for name in FILES}
        receipt = (directory / RECEIPT).read_bytes()
        RuntimeReceipt.verified(directory, receipt, data)
        bindings = {"qtTranslate": module + ".qtTranslate"}
        for marker in MARKERS:
            owner = module if marker in ID_MARKERS else "qgis.PyQt.QtCore"
            bindings[marker] = f"{owner}.{marker}"
        index.runtime(module, bindings)
        return [directory / name for name in (*FILES, RECEIPT)]

    def _assign(self, result: Analysis, paths: list[Path]) -> None:
        domains = self.config.domains
        if "" in domains:
            return
        result.domains = {name: {} for name in domains}
        for file in paths:
            path = file.relative_to(self.root).as_posix()
            if owner := domain_for(path, domains):
                result.source_domains[path] = owner
        for name in domains:
            if name not in result.source_domains.values():
                raise ValueError(f"No source files for domain {name}")
