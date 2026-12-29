# SPDX-License-Identifier: GPL-2.0-or-later

import os
import posixpath
import re
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import ClassVar
from xml.etree import ElementTree as ET

from qgsmith.features.project.context import ProjectContext
from qgsmith.features.project.modules import ModuleLayout
from qgsmith.features.project.paths import input_files, relative_path


@dataclass(frozen=True)
class Resource:
    """A Qt resource entry with physical and virtual paths."""

    source: Path
    qt_path: str


@dataclass(frozen=True)
class Collection:
    """An existing QRC or an in-memory collection declared in TOML."""

    origin: str
    target: Path
    entries: tuple[Resource, ...]
    qrc: Path | None = None
    xml: bytes = b""
    directories: tuple[Path, ...] = ()
    COMPILER: ClassVar[str] = "rcc"

    def compile(self) -> str:
        """Run rcc; generated XML is removed even if compilation fails."""
        if not self.entries and (self.qrc is None or self.directories):
            return "# This collection contains no resources.\n"
        if self.qrc is not None:
            return self._run(self.qrc)
        with TemporaryDirectory(prefix="qgsmith-rcc-") as temporary:
            path = Path(temporary) / "collection.qrc"
            path.write_bytes(self.xml)
            return self._run(path)

    def _run(self, path: Path) -> str:
        try:
            result = subprocess.run(
                [
                    self.COMPILER,
                    "-g",
                    "python",
                    "--compress-algo",
                    "zlib",
                    str(path),
                ],
                check=True,
                capture_output=True,
                encoding="utf-8",
                # Qt otherwise embeds input mtimes in the resource tree.
                env={**os.environ, "SOURCE_DATE_EPOCH": "1"},
            )
        except FileNotFoundError as error:
            raise ValueError(
                "rcc is not available on PATH; install Qt tools"
            ) from error
        except subprocess.CalledProcessError as error:
            raise ValueError(
                f"{self.origin}: rcc failed (exit {error.returncode}); "
                "check the resource files and Qt tools"
            ) from error
        code, count = re.subn(
            r"^from (?:PySide[26]|PyQt[56]) import QtCore$",
            "from qgis.PyQt import QtCore",
            result.stdout,
            flags=re.MULTILINE,
        )
        if count != 1:
            raise ValueError(f"Unexpected rcc Python output for {self.origin}")
        compile(code, self.origin, "exec")
        return code


def collections(project: ProjectContext) -> list[Collection]:
    """Read both resource models and reject duplicate virtual Qt paths."""
    layout = ModuleLayout(project, "resources", "{stem}_rc.py")
    configured = layout.settings.get("collections", [])
    if not isinstance(configured, list):
        raise ValueError("resources.collections must be an array of tables")
    result = [
        _qrc(project, layout, path)
        for path in layout.inputs(".qrc", "resource file")
    ]
    result.extend(
        _declared(project, layout, index, item)
        for index, item in enumerate(configured, start=1)
    )
    paths = {}
    for collection in result:
        for entry in collection.entries:
            origin = f"{collection.origin} ({entry.source})"
            previous = paths.setdefault(entry.qt_path, (collection, origin))
            if previous[0] is not collection:
                raise ValueError(
                    f"Duplicate Qt resource {entry.qt_path}: "
                    f"{previous[1]} and {origin}"
                )
    return result


def _qt_path(prefix: str, alias: str) -> str:
    return ":/" + posixpath.normpath(f"/{prefix}/{alias}").lstrip("/")


def is_declared_qrc_input(project: ProjectContext, target: Path) -> bool:
    """Check QRC declarations before a prospective target exists.

    A directory resource also includes new files outside hidden subpaths.
    """
    layout = ModuleLayout(project, "resources", "{stem}_rc.py")
    for path in layout.inputs(".qrc", "resource file"):
        origin = path.relative_to(project.root).as_posix()
        root = _read_qrc(path, origin)
        if any(
            _includes_qrc_target(_qrc_source(path, origin, node), target)
            for group in root
            for node in group
        ):
            return True
    return False


def qrc_watch_paths(path: Path) -> Iterator[Path]:
    """Yield existing and missing resource inputs referenced by a QRC.

    Watch must detect a missing input being restored, even when the collection
    cannot presently be compiled. Directory references also include new files.
    """
    root = _read_qrc(path, str(path))
    for node in root.findall("qresource/file"):
        source = _qrc_source(path, str(path), node, resolve=False)
        yield source
        if source.is_dir():
            for directory in _directory_tree(source, frozenset()):
                yield from (
                    file
                    for file in directory.iterdir()
                    if not file.name.startswith(".")
                )


def _includes_qrc_target(source: Path, target: Path) -> bool:
    return source == target or (
        source.is_dir()
        and target.is_relative_to(source)
        and not any(
            part.startswith(".") for part in target.relative_to(source).parts
        )
    )


def _qrc(
    project: ProjectContext, layout: ModuleLayout, path: Path
) -> Collection:
    origin = path.relative_to(project.root).as_posix()
    root = _read_qrc(path, origin)
    directories: set[Path] = set()
    entries = _qrc_entries(path, origin, root, directories)
    return Collection(
        origin,
        layout.target(path.stem, path),
        entries,
        qrc=path,
        directories=tuple(sorted(directories)),
    )


def _read_qrc(path: Path, origin: str) -> ET.Element:
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as error:
        raise ValueError(f"{origin}: {error}") from error
    except LookupError as error:
        # ElementTree raises a plain LookupError for unknown XML encodings.
        if type(error) is not LookupError:
            raise
        raise ValueError(f"{origin}: {error}") from error
    if root.tag != "RCC" or any(group.tag != "qresource" for group in root):
        raise ValueError(f"{origin}: expected RCC with qresource elements")
    return root


def _qrc_entries(
    path: Path, origin: str, root: ET.Element, directories: set[Path]
) -> tuple[Resource, ...]:
    seen = {}
    entries = (
        (group.get("lang", ""), entry)
        for group in root
        for node in group
        for entry in _qrc_files(path, origin, group, node, directories)
    )
    for language, entry in entries:
        identity = (entry.qt_path, language)
        if identity in seen:
            raise ValueError(
                f"{origin}: duplicate Qt resource {entry.qt_path}: "
                f"{seen[identity].source} and {entry.source}"
            )
        seen[identity] = entry
    # Qt allows language variants of a resource within the same QRC.
    return tuple(seen.values())


def _qrc_source(
    path: Path, origin: str, node: ET.Element, *, resolve: bool = True
) -> Path:
    body = (node.text or "").strip()
    if node.tag != "file" or len(node) or not body:
        raise ValueError(f"{origin}: expected a resource file path")
    source = path.parent / body
    return source.resolve() if resolve else source


def _qrc_files(
    path: Path,
    origin: str,
    group: ET.Element,
    node: ET.Element,
    directories: set[Path],
) -> list[Resource]:
    source = _qrc_source(path, origin, node)
    body = (node.text or "").strip()
    alias = posixpath.normpath(node.get("alias") or body).lstrip("/")
    while alias.startswith("../"):
        alias = alias[3:]
    prefix = group.get("prefix", "")
    if source.is_file():
        return [Resource(source, _qt_path(prefix, alias))]
    if source.is_dir():
        tree = _directory_tree(source, frozenset())
        directories.update(path.resolve() for path in tree)
        return [
            Resource(file, _qt_path(prefix, f"{alias}/{file.name}"))
            for directory in tree
            for file in sorted(directory.iterdir())
            if not file.name.startswith(".") and file.is_file()
        ]
    raise ValueError(f"{origin}: invalid or missing resource file: {body}")


def _directory_tree(directory: Path, ancestors: frozenset[Path]) -> list[Path]:
    # Like rcc, follow non-hidden directory links; rglob omits their contents.
    physical = directory.resolve()
    if physical in ancestors:
        raise ValueError(f"Recursive Qt resource directory: {directory}")
    directories = [directory]
    for path in sorted(directory.iterdir()):
        if not path.name.startswith(".") and path.is_dir():
            directories.extend(_directory_tree(path, ancestors | {physical}))
    return directories


def _declared(
    project: ProjectContext, layout: ModuleLayout, index: int, item: object
) -> Collection:
    key = f"resources.collections[{index}]"
    if not isinstance(item, dict) or set(item) - {
        "name",
        "prefix",
        "base",
        "files",
    }:
        raise ValueError(
            f"{key} requires name and files, with optional prefix and base"
        )
    name = item.get("name")
    prefix = item.get("prefix", "/")
    if not isinstance(name, str) or not name:
        raise ValueError(f"{key}.name must be a non-empty string")
    if (
        not isinstance(prefix, str)
        or not prefix.startswith("/")
        or ".." in prefix.split("/")
        or "\\" in prefix
        or "\x00" in prefix
    ):
        raise ValueError(
            f"{key}.prefix requires an absolute Qt resource prefix"
        )
    origin = f"{key} ({name})"
    base = project.root / relative_path(item.get("base", "."), f"{key}.base")
    patterns = item.get("files")
    sources = input_files(
        project.root,
        patterns,
        f"{key}.files",
        ignored=project.is_in_build_output,
        allow_empty_globs=True,
    )
    if not patterns or not base.is_dir():
        raise ValueError(
            f"{origin} requires input files and an existing base directory"
        )

    xml = ET.Element("RCC")
    group = ET.SubElement(xml, "qresource", prefix=prefix)
    entries = []
    for source in sources:
        if not source.is_relative_to(base):
            raise ValueError(f"{origin}: {source} is outside base {base}")
        alias = source.relative_to(base).as_posix()
        ET.SubElement(group, "file", alias=alias).text = source.as_posix()
        entries.append(Resource(source, _qt_path(prefix, alias)))
    return Collection(
        origin, layout.target(name), tuple(entries), xml=ET.tostring(xml)
    )
