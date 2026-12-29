# SPDX-License-Identifier: GPL-2.0-or-later

from collections.abc import Callable, Mapping
from fnmatch import fnmatchcase
from functools import partial
from glob import has_magic
from pathlib import Path, PureWindowsPath
from string import Formatter

_DEVICE_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    "CONIN$",
    "CONOUT$",
    *(
        f"{prefix}{digit}"
        for prefix in ("COM", "LPT")
        for digit in "123456789¹²³"
    ),
}


def matches(path: str, globs: list[str]) -> bool:
    """Match a project-relative path, including zero directories for '**/'."""
    return any(
        fnmatchcase(path, glob)
        or ("**/" in glob and fnmatchcase(path, glob.replace("**/", "")))
        or path.startswith(glob.rstrip("/*") + "/")
        for glob in globs
    )


def contained_path(root: Path, file: Path) -> str:
    """Return a project-relative POSIX path and reject escaping inputs."""
    relative = file.relative_to(root)
    if ".." in relative.parts or not file.resolve().is_relative_to(root):
        raise ValueError(f"Path outside project: {relative}")
    return relative.as_posix()


def relative_path(value: object, key: str) -> Path:
    """Read a portable relative path, allowing '.' for a directory."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} requires a relative path")
    path = PureWindowsPath(value)
    if (
        path.anchor
        or ".." in path.parts
        or any(character in value for character in "\\:\x00\r\n")
    ):
        raise ValueError(f"Invalid relative path for {key}: {value!r}")
    return Path(value)


def output_path(value: object, key: str) -> Path:
    """Read a portable output path containing literal filesystem names."""
    path = relative_path(value, key)
    if any(not _portable_name(part) for part in path.parts):
        raise ValueError(f"Invalid output path for {key}: {value!r}")
    return path


def reject_python_cache(path: Path) -> None:
    """Reject a generator destination in a Python cache directory."""
    if any(part.casefold() == "__pycache__" for part in path.parts):
        raise ValueError(f"Generated output uses __pycache__: {path}")


def input_files(
    root: Path,
    value: object,
    key: str,
    *,
    suffix: str = "",
    label: str = "file",
    ignored: Callable[[Path], bool] | None = None,
    allow_empty_globs: bool = False,
) -> list[Path]:
    """Expand project-relative patterns in stable order, skipping outputs."""
    if not isinstance(value, list):
        raise ValueError(f"{key} must be a list of paths")
    expand = partial(
        _matches,
        root,
        key=key,
        suffix=suffix,
        label=label,
        ignored=ignored,
        allow_empty_globs=allow_empty_globs,
    )
    return sorted({path for pattern in value for path in expand(pattern)})


def filename(
    template: object, fields: Mapping[str, str], suffix: str, key: str
) -> str:
    """Render a filename with plain placeholders and a required extension."""
    if not isinstance(template, str):
        raise ValueError(f"{key} must be a filename template")
    try:
        for _, name, spec, conversion in Formatter().parse(template):
            if name is not None and (name not in fields or spec or conversion):
                raise ValueError(f"Invalid placeholder: {name}")
        rendered = template.format_map(fields)
        path = output_path(rendered, key)
        if path.name != rendered or path.suffix != suffix:
            raise ValueError(f"Expected a {suffix} filename")
    except ValueError as error:
        raise ValueError(f"Invalid {key}: {template!r}: {error}") from error
    return rendered


def _is_input(root: Path, path: Path, suffix: str) -> bool:
    return (
        path.is_file()
        and path.resolve().is_relative_to(root)
        and (not suffix or path.suffix == suffix)
    )


def _portable_name(name: str) -> bool:
    return (
        not name.endswith((".", " "))
        and name.partition(".")[0].rstrip().upper() not in _DEVICE_NAMES
        and not any(
            character in '<>"|?*' or ord(character) < 32 for character in name
        )
    )


def _matches(
    root: Path,
    pattern: object,
    *,
    key: str,
    suffix: str,
    label: str,
    ignored: Callable[[Path], bool] | None,
    allow_empty_globs: bool,
) -> list[Path]:
    relative = relative_path(pattern, key)
    matches = sorted(root.glob(relative.as_posix())) if relative.parts else []
    if not matches and not (
        allow_empty_globs and has_magic(relative.as_posix())
    ):
        raise ValueError(f"No {label} matches {pattern}")
    if ignored is not None:
        matches = [path for path in matches if not ignored(path)]
    for path in matches:
        if not _is_input(root, path, suffix):
            raise ValueError(f"Invalid {label} in {key}: {path}")
    return matches
