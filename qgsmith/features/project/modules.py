# SPDX-License-Identifier: GPL-2.0-or-later

import keyword
from collections.abc import Callable
from pathlib import Path

from .context import ProjectContext
from .paths import filename, input_files, output_path, reject_python_cache


class ModuleLayout:
    """Resolve inputs and package-relative targets for a Qt component."""

    def __init__(
        self,
        project: ProjectContext,
        section: str,
        default: str,
        *,
        suffix: str = ".py",
        settings: dict | None = None,
    ):
        self.project = project
        self.section = section
        self.settings = (
            project.settings(section) if settings is None else settings
        )
        self.suffix = suffix
        obsolete = self.settings.keys() & {
            "ui-files",
            "qrc-files",
            "target-prefix",
            "target-suffix",
        }
        if section != "forms" and "compile" in self.settings:
            obsolete.add("compile")
        if obsolete:
            raise ValueError(
                f"Obsolete {section} settings: {', '.join(sorted(obsolete))}; "
                "use files and filename"
            )
        self.output = (
            output_path(self.settings["output"], f"{section}.output")
            if "output" in self.settings
            else None
        )
        self.template = self.settings.get("filename", default)
        self.target("example")

    def inputs(
        self,
        suffix: str,
        label: str,
        *,
        ignored: Callable[[Path], bool] | None = None,
        allow_empty_globs: bool = False,
    ) -> list[Path]:
        """Return the configured input files under the project root."""

        def skip(path: Path) -> bool:
            return self.project.is_in_build_output(path) or (
                ignored is not None and ignored(path)
            )

        return input_files(
            self.project.root,
            self.settings.get("files", []),
            f"{self.section}.files",
            suffix=suffix,
            label=label,
            ignored=skip,
            allow_empty_globs=allow_empty_globs,
        )

    def target(self, stem: str, source: Path | None = None) -> Path:
        """Resolve an output relative to the installed plugin package."""
        name = filename(
            self.template,
            {"stem": stem},
            self.suffix,
            f"{self.section}.filename",
        )
        module = Path(name).stem
        if self.suffix == ".py" and (
            not module.isidentifier()
            or keyword.iskeyword(module)
            or module == "__init__"
        ):
            raise ValueError(f"Invalid {self.section} module: {module}")
        directory = self.output
        if directory is None and source is not None:
            if not source.is_relative_to(self.project.source_root):
                raise ValueError(
                    f"{source} is outside the plugin package; "
                    f"set {self.section}.output"
                )
            directory = source.relative_to(self.project.source_root).parent
        target = (directory or Path()) / name
        reject_python_cache(target)
        return target
