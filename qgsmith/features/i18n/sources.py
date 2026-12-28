"""Index plugin sources without opening translation catalogs."""

import io
import os
import tokenize
from fnmatch import fnmatchcase
from pathlib import Path

from qgsmith.features.build_cmd.localization import (
    TEXT_FIELDS,
    original_fields,
)
from qgsmith.project.context import ProjectContext

from ._inputs import INPUT_ERRORS, safe
from ._python import ID_MARKERS, MARKERS, Analyzer
from ._symbols import Index
from .config import Configuration, Domain, patterns
from .model import Analysis, Location, Message
from .setup import FILES, RECEIPT, RuntimeReceipt
from .xml import DesignerForm


class SourceIndex:
    """Discover forms, runtime bindings and modules for a project scan.

    Resolve symbols and validate IDs across the entire plugin before filtering
    the requested domains. Generated resource and form modules are excluded.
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
            "node_modules",
        }
    )

    def __init__(self, project: ProjectContext, config: Configuration):
        self.project = project
        self.config = config
        self.root = project.root
        self.source = project.source_root
        excluded = project.qgsmith_settings.get("exclude-files", [])
        self.exclude = patterns(excluded) + config.exclude

    def extract(self, result: Analysis, domain: list[str] | None) -> None:
        """Populate the analysis, keeping diagnostics from unreadable files."""
        index = Index()
        paths = self._paths(index)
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
        relative = safe(self.root, file)
        include = self.config.include
        return not matches(relative, self.exclude) and (
            not include or matches(relative, include)
        )

    def _visit(self, folder: Path) -> bool:
        relative = folder.relative_to(self.root).as_posix() + "/"
        if folder.name in self._ignored or matches(relative, self.exclude):
            return False
        safe(self.root, folder)
        return True

    def _paths(self, index: Index) -> list[Path]:
        def fail(error: OSError) -> None:
            raise error

        safe(self.root, self.source)
        paths = set()
        for directory, folders, files in os.walk(self.source, onerror=fail):
            folder = Path(directory)
            if "pyvenv.cfg" in files:
                folders.clear()
                continue
            if RECEIPT in files:
                self._runtime(index, folder)
                files = [name for name in files if name not in FILES]
            folders[:] = sorted(n for n in folders if self._visit(folder / n))
            candidates = (folder / n for n in sorted(files))
            paths.update(p for p in candidates if self._selected(p))
        return sorted(paths - self._generated())

    def _generated(self) -> set[Path]:
        resources = self.project.qgsmith_settings.get("resources", {})
        if not isinstance(resources, dict):
            raise ValueError("Expected resources table")
        generated = set()
        for pattern in patterns(resources.get("qrc-files", [])):
            for qrc in self.root.glob(pattern):
                safe(self.root, qrc)
                prefix = resources.get("target-prefix", "")
                suffix = resources.get("target-suffix", "")
                name = f"{prefix}{qrc.stem}{suffix}.py"
                generated.add(qrc.with_name(name))
        return generated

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

    def _runtime(self, index: Index, directory: Path) -> None:
        module = self._module(directory / "__init__.py")
        data = {name: (directory / name).read_bytes() for name in FILES}
        receipt = (directory / RECEIPT).read_bytes()
        RuntimeReceipt.verified(directory, receipt, data)
        bindings = {"qtTranslate": module + ".qtTranslate"}
        for marker in MARKERS:
            owner = module if marker in ID_MARKERS else "qgis.PyQt.QtCore"
            bindings[marker] = f"{owner}.{marker}"
        index.runtime(module, bindings)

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


def matches(path: str, globs: list[str]) -> bool:
    return any(
        fnmatchcase(path, g)
        or ("**/" in g and fnmatchcase(path, g.replace("**/", "")))
        or path.startswith(g.rstrip("/*") + "/")
        for g in globs
    )


def domain_for(path: str, domains: dict[str, Domain]) -> str | None:
    owners = [
        name
        for name, group in domains.items()
        if matches(path, group.include) and not matches(path, group.exclude)
    ]
    if len(owners) > 1:
        raise ValueError(f"Overlapping domains for {path}: {owners}")
    return owners[0] if owners else None
