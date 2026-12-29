# SPDX-License-Identifier: GPL-2.0-or-later

"""Keep diagnostic logs separate from command inputs and project files."""

import os
import stat
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from fnmatch import fnmatch
from functools import cache
from pathlib import Path
from typing import TextIO

import typer

from qgsmith.features.project.context import ProjectContext
from qgsmith.features.resources.compiler import (
    collections,
    is_declared_qrc_input,
)

_HEADER = b"# qgsmith diagnostic log\n"
_PATH_OPTIONS = (
    "archive",
    "file",
    "source",
    "files",
    "sources",
    "target",
    "output",
    "qgis",
    "qgis_project",
    "selector",
    "tool",
)


def validate_log_path(ctx: typer.Context, path: Path) -> None:
    """Reject input and output collisions before opening a log."""
    command = ctx.find_root().obj
    try:
        resolved = path.resolve()
    except RuntimeError as error:
        raise typer.BadParameter(
            "Cannot resolve log path", param_hint="--log-file"
        ) from error
    project_dir = command.explicit_project
    if ctx.command_path.endswith(" project create") and (
        project_dir is not None or ctx.params.get("name")
    ):
        project_dir = project_dir or command.cwd / (
            ctx.params.get("name") or ""
        )
        if resolved.is_relative_to(project_dir.resolve()):
            _reject(path, "would be inside the project being created")
    if _explicit_overlap(ctx, command.cwd, resolved):
        _reject(path, "overlaps a command input or output")

    project_dir = project_dir or next(
        (
            parent
            for parent in (command.cwd, *command.cwd.parents)
            if (parent / "pyproject.toml").is_file()
        ),
        None,
    )
    if project_dir is not None and (project_dir / "pyproject.toml").is_file():
        _check_project_paths(ctx, path, resolved)


def _explicit_overlap(ctx: typer.Context, cwd: Path, log: Path) -> bool:
    directory_output = ctx.command_path.endswith(
        (
            " project build",
            " project watch",
            " package build",
            " plugin install",
            " plugin uninstall",
        )
    )
    return any(
        _overlaps(
            cwd / value, log, directory=key == "output" and directory_output
        )
        for key in _PATH_OPTIONS
        for value in _path_arguments(ctx.params.get(key))
    ) or (
        ctx.command_path.endswith((" qgis python", " qgis run"))
        and any(
            _overlaps(cwd / value, log)
            for value in ctx.args
            if value and not value.startswith("-")
        )
    )


def _path_arguments(values: object) -> Iterator[Path]:
    items = values if isinstance(values, list) else [values]
    return (Path(item) for item in items if isinstance(item, (str, Path)))


def _overlaps(path: Path, log: Path, *, directory: bool = False) -> bool:
    resolved = path.resolve()
    return resolved == log or (
        (directory or resolved.is_dir()) and log.is_relative_to(resolved)
    )


def _check_project_paths(
    ctx: typer.Context, path: Path, resolved: Path
) -> None:
    project = ctx.find_root().obj.project()
    configured = _paths(project.project_settings) + _paths(
        project.qgsmith_settings
    )
    if any(_overlaps(project.root / value, resolved) for value in configured):
        _reject(path, "overlaps a configured project input or output")
    if project.settings("resources") and _is_resource_input(project, resolved):
        _reject(path, "is a Qt resource input")
    if not resolved.is_relative_to(project.root):
        return
    relative = resolved.relative_to(project.root)
    if resolved.suffix.lower() in {
        ".py",
        ".ui",
        ".qrc",
        ".ts",
        ".xlf",
        ".xliff",
        ".po",
        ".pot",
        ".qm",
        ".zip",
    } or project.is_in_build_output(resolved):
        _reject(path, "uses a project input or output file type or path")
    reserved = {
        "pyproject.toml",
        ".gitignore",
        ".pre-commit-config.yaml",
        ".vscode/settings.json",
        ".vscode/launch.json",
        ".qgsmith/configure.json",
        ".qgsmith-install.json",
        ".qgsmith-runtime.json",
    }
    if (
        relative.as_posix() in reserved
        or relative.name in reserved
        or relative.parts[:1] == (".git",)
    ):
        _reject(path, "overlaps project configuration")
    if any(
        _matches_file(relative, pattern)
        for pattern in _paths(project.qgsmith_settings, patterns=True)
    ):
        _reject(path, "matches configured project files")


def _is_resource_input(project: ProjectContext, target: Path) -> bool:
    if not target.exists():
        return is_declared_qrc_input(project, target)
    return any(
        entry.source.resolve() == target
        for collection in collections(project)
        for entry in collection.entries
    )


def _matches_file(path: Path, pattern: str) -> bool:
    """Match a prospective file using the same components as Path.glob."""

    @cache
    def walk(parts: tuple[str, ...], glob: tuple[str, ...]) -> bool:
        if not glob:
            return not parts
        if glob[0] == "**":
            return any(
                walk(parts[index:], glob[1:])
                for index in range(len(parts) + 1)
            )
        return (
            bool(parts)
            and fnmatch(parts[0], glob[0])
            and walk(parts[1:], glob[1:])
        )

    return walk(path.parts, Path(pattern).parts)


def _paths(config: Mapping, *, patterns: bool = False) -> list[str]:
    """Collect file declarations, including entries in arrays of tables."""
    return [
        path
        for key, value in config.items()
        for path in _path_values(key, value, patterns)
    ]


def _path_values(key: str, value: object, patterns: bool) -> list[str]:
    if isinstance(value, Mapping):
        return _paths(value, patterns=patterns)
    if isinstance(value, list):
        direct = (
            [item for item in value if isinstance(item, str)]
            if patterns and key == "files"
            else []
        )
        nested = [
            path
            for item in value
            if isinstance(item, Mapping)
            for path in _paths(item, patterns=patterns)
        ]
        return direct + nested
    if (
        not patterns
        and isinstance(value, str)
        and value != "."
        and key in {"file", "readme", "source", "icon", "output"}
    ):
        return [value]
    return []


@contextmanager
def open_diagnostic_log(path: Path) -> Iterator[TextIO]:
    """Create a fresh log or append only to an existing qgsmith log.

    Verify the open descriptor before writing: links and non-regular files
    do not become log targets, even if they contain the log header.
    """
    # Normalize lexical '..' without following symbolic links.
    raw_path = path.absolute()
    path = Path(os.path.abspath(raw_path))
    if path != raw_path.resolve():
        _reject(path, "must not use a symbolic link")
    flags = os.O_RDWR | os.O_APPEND | getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags | os.O_CREAT | os.O_EXCL, 0o600)
        fresh = True
    except FileExistsError:
        previous = path.lstat()
        _check_regular(path, previous)
        fd = os.open(path, flags)
        fresh = False
    try:
        opened = os.fstat(fd)
        _check_regular(path, opened)
        if (
            not os.path.samestat(opened, path.lstat())
            or path != path.resolve()
        ):
            _reject(path, "changed while opening")
        if not fresh and (
            not os.path.samestat(previous, opened)
            or os.read(fd, len(_HEADER)) != _HEADER
        ):
            _reject(path, "already exists and is not a qgsmith diagnostic log")
        with os.fdopen(
            fd, "a", encoding="utf-8", newline="\n", closefd=False
        ) as stream:
            if fresh:
                stream.write(_HEADER.decode("ascii"))
                stream.flush()
            yield stream
    finally:
        os.close(fd)


def _check_regular(path: Path, info: os.stat_result) -> None:
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        _reject(path, "must be a regular file without symbolic or hard links")


def _reject(path: Path, reason: str) -> None:
    raise typer.BadParameter(f"{path}: {reason}", param_hint="--log-file")
