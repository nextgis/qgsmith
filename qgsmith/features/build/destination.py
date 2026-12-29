# SPDX-License-Identifier: GPL-2.0-or-later

from pathlib import Path

from qgsmith.features.project.context import ProjectContext
from qgsmith.features.project.paths import reject_python_cache


def check_destination(directory: Path) -> None:
    """Reject unsafe directories before taking a lock or writing output."""
    reject_python_cache(directory)
    if directory.resolve() != directory:
        raise ValueError(f"Unsafe build output: {directory}")
    for parent in (directory, *directory.parents):
        if (parent / "pyvenv.cfg").is_file():
            raise ValueError(
                f"Build output is inside a Python environment: {parent}"
            )


def check_package_destination(
    project: ProjectContext, directory: Path, *, label: str
) -> None:
    """Keep package output disjoint from sources, except for flat projects."""
    check_destination(directory)
    source = project.source_root
    if source.is_relative_to(directory) or (
        source != project.root and directory.is_relative_to(source)
    ):
        raise ValueError(
            f"{label} output overlaps plugin sources: {directory}"
        )
