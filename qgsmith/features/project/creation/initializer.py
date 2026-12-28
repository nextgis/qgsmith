"""Create a minimal QGIS plugin project from scratch."""

import keyword
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from qgsmith.features.project.context import validate_package_name
from qgsmith.features.project.creation.templates import Templates
from qgsmith.infrastructure.filesystem.text import AtomicTextWriter


class InitError(RuntimeError):
    """Raised when a plugin project cannot be initialized."""


@dataclass(frozen=True)
class CreateOptions:
    name: str
    qgis_min_version: str = "3.40"
    qgis_max_version: str = "4.99"
    with_tests: bool = False
    force: bool = False
    layout: str = "src"  # "src" or "root"
    progress: Callable[[str], None] | None = None


class ProjectInitializer:
    """Create the minimal file set required by a QGIS plugin project.

    The scaffold intentionally omits ``metadata.txt``: QGIS needs it at
    load time, but qgsmith generates it later in ``install`` and ``pack``
    from ``[project]`` and ``[tool.qgsmith]``. This keeps the repository
    free of duplicated version and metadata fields.
    """

    def __init__(self, writer: AtomicTextWriter | None = None):
        self._writer = writer or AtomicTextWriter()

    def initialize(self, root: Path, options: CreateOptions) -> Path:
        log = options.progress or (lambda _: None)
        root = root.resolve()
        files = self._render_files(root, options)
        pyproject_path = root / "pyproject.toml"
        log(f":: Scaffolding {root}")
        if pyproject_path.exists() and not options.force:
            raise InitError(
                f"{pyproject_path} already exists; pass --force to overwrite"
            )
        if not options.force:
            conflict = next(
                (path for path in files if path.exists() or path.is_symlink()),
                None,
            )
            if conflict is not None:
                raise InitError(
                    f"{conflict} already exists; choose an empty directory "
                    "or pass --force"
                )
        for path in sorted(files):
            log(f"::   write {path.relative_to(root)}")
        self._writer.write_many(tuple(files.items()))
        log(":: Scaffold complete")
        return root

    def _render_files(
        self, root: Path, options: CreateOptions
    ) -> dict[Path, str]:
        package_name = self.source_package_name(options.name)
        if options.layout not in ("src", "root"):
            raise InitError(
                f"Unknown layout {options.layout!r}; use 'src' or 'root'"
            )
        source = (
            root / "src" / package_name if options.layout == "src" else root
        )
        packages = (
            f'["src/{package_name}"]' if options.layout == "src" else '["."]'
        )
        pythonpath = '["src"]' if options.layout == "src" else '[".."]'
        substitutions = {
            "project_name": options.name,
            "package_name": package_name,
            "source": source.relative_to(root).as_posix(),
            "qgis_min_version": options.qgis_min_version,
            "qgis_max_version": options.qgis_max_version,
            "packages": packages,
            "pythonpath": pythonpath,
        }
        files: dict[Path, str] = {
            root / "pyproject.toml": Templates.PYPROJECT.substitute(
                substitutions
            ),
            root / "README.md": Templates.README.substitute(substitutions),
            root / ".gitignore": Templates.GITIGNORE.substitute(substitutions),
            root / "LICENSE": Templates.LICENSE.substitute(substitutions),
            source / "__init__.py": Templates.PACKAGE_INIT.substitute(
                substitutions
            ),
            source / "plugin.py": Templates.PLUGIN.substitute(substitutions),
        }
        if options.with_tests:
            tests = root / "tests"
            files[tests / "__init__.py"] = Templates.TESTS_INIT.substitute(
                substitutions
            )
            files[tests / "test_plugin.py"] = Templates.TEST_PLUGIN.substitute(
                substitutions
            )
        return files

    @staticmethod
    def source_package_name(project_name: str) -> str:
        """Derive a valid Python package name from the project name."""
        try:
            validate_package_name(project_name)
        except ValueError as error:
            raise InitError(str(error)) from error
        package_name = re.sub(r"[^a-zA-Z0-9_]", "_", project_name)
        if not package_name.isidentifier() or keyword.iskeyword(package_name):
            raise InitError(
                f"Cannot derive a Python package name from {project_name!r}"
            )
        return package_name
