# SPDX-License-Identifier: GPL-2.0-or-later

import keyword
from pathlib import Path

from .context import ProjectContext
from .paths import filename, input_files, output_path, reject_python_cache


class ModuleLayout:
    """Resolve inputs and package-relative targets for a Qt component."""

    def __init__(self, project: ProjectContext, section: str, default: str):
        self.project = project
        self.section = section
        self.settings = project.settings(section)
        obsolete = self.settings.keys() & {
            "ui-files",
            "qrc-files",
            "target-prefix",
            "target-suffix",
            "compile",
        }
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

    def inputs(self, suffix: str, label: str) -> list[Path]:
        """Return the configured input files under the project root."""
        return input_files(
            self.project.root,
            self.settings.get("files", []),
            f"{self.section}.files",
            suffix=suffix,
            label=label,
            ignored=self.project.is_in_build_output,
        )

    def target(self, stem: str, source: Path | None = None) -> Path:
        """Resolve a module relative to the installed plugin package."""
        name = filename(
            self.template, {"stem": stem}, ".py", f"{self.section}.filename"
        )
        module = Path(name).stem
        if (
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
