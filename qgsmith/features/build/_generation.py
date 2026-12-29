# SPDX-License-Identifier: GPL-2.0-or-later

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterable
from functools import cached_property
from hashlib import sha256
from pathlib import Path
from typing import TypedDict

from qgsmith import __version__
from qgsmith.features.project.build_state import FileIdentity
from qgsmith.features.project.context import ProjectContext

from .publication import BuildPublication

_IMPLEMENTATION = Path(__file__).resolve().parents[2]
_TOOL_ENV = (
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "LC_MESSAGES",
    "LD_LIBRARY_PATH",
    "PYTHONHOME",
    "PYTHONPATH",
    "QT_PLUGIN_PATH",
    "QT_SELECT",
    "QTTOOLDIR",
)


class GeneratorInputs(TypedDict):
    """Inputs shared by generator reuse and inventory status."""

    files: Iterable[Path]
    tools: tuple[str, ...]
    settings: object


class Generation:
    """Reuse verified outputs and record successful generation fingerprints.

    Create one per build. The publication lock must cover reuse and delivery.
    A fresh output directory may compile without reading receipt state.
    """

    def __init__(
        self,
        project: ProjectContext,
        publication: BuildPublication,
        *,
        reuse: bool,
        before_generation: Callable[[set[Path]], None] | None = None,
    ):
        self._project = project
        self._publication = publication
        self.reuse = reuse
        self._before_generation = before_generation
        self._tools: dict[str, tuple[str, str, str] | None] = {}
        self._hashes: dict[Path, str] = {}
        self._inputs: set[Path] = set()
        self.fingerprints: dict[Path, str] = {}

    def check_targets(self, targets: set[Path], inputs: set[Path]) -> None:
        """Validate destinations against the full build input set."""
        self._inputs = self._publication.check_inputs(inputs)
        self._publication.check_generator_targets(targets, self._inputs)
        if self._before_generation is not None:
            self._before_generation(self._inputs)

    def verify_inputs(self) -> None:
        """Reject publication if a fingerprinted source changed in flight."""
        for path, digest in self._hashes.items():
            if digest != _file_hash(path):
                raise ValueError(
                    f"Generator input changed during build: {path}"
                )

    def text(
        self,
        target: Path,
        generate: Callable[[], str],
        *,
        files: Iterable[Path],
        tools: tuple[str, ...],
        settings: object,
    ) -> str:
        """Return owned UTF-8 output or generate a new text artifact."""
        return self.binary(
            target,
            lambda: generate().encode("utf-8"),
            files=files,
            tools=tools,
            settings=settings,
        ).decode("utf-8")

    def binary(
        self,
        target: Path,
        generate: Callable[[], bytes],
        *,
        files: Iterable[Path],
        tools: tuple[str, ...],
        settings: object,
    ) -> bytes:
        """Return owned binary output or generate a new artifact."""
        self._publication.check_generator_targets({target}, self._inputs)
        files = tuple(sorted(set(files)))
        fingerprint = self._fingerprint(files, tools, settings)
        if fingerprint is None:
            return generate()
        entry = self._previous.get(target) if self.reuse else None
        if entry is not None and entry[0] == fingerprint:
            data = self._publication.read_generated(target, entry[1])
            if data is not None:
                self.fingerprints[target] = fingerprint
                return data
        output = generate()
        self.fingerprints[target] = fingerprint
        return output

    def status(
        self,
        target: Path,
        *,
        files: Iterable[Path],
        tools: tuple[str, ...],
        settings: object,
    ) -> str:
        """Compare generator fingerprints without compiling."""
        fingerprint = self._fingerprint(sorted(set(files)), tools, settings)
        return self._publication.target_status(target, fingerprint)

    @cached_property
    def _previous(self) -> dict[Path, tuple[str, FileIdentity]]:
        return self._publication.generation_state()

    @cached_property
    def _configuration(self) -> str:
        project = self._project
        path = project.root / "pyproject.toml"
        return _digest(
            [
                self._hash(path) if path.is_file() else None,
                project.name,
                str(project.source_root),
                project.project_settings,
                project.qgsmith_settings,
            ]
        )

    @cached_property
    def _implementation(self) -> str:
        # A development checkout can change generator behavior without
        # changing the installed distribution version.
        sources = ["forms", "resources", "i18n", "project", "build"]
        files = sorted(
            path
            for name in sources
            for path in (_IMPLEMENTATION / "features" / name).rglob("*.py")
        )
        return _digest(
            [
                __version__,
                sys.version,
                [
                    (path.relative_to(_IMPLEMENTATION), _file_hash(path))
                    for path in files
                ],
            ]
        )

    def _fingerprint(
        self, files: Iterable[Path], tools: tuple[str, ...], settings: object
    ) -> str | None:
        resolved = [self._tool(name) for name in tools]
        if None in resolved:
            return None
        return _digest(
            [
                self._implementation,
                self._configuration,
                resolved,
                [os.environ.get(name) for name in _TOOL_ENV],
                [(str(path), self._hash(path)) for path in files],
                settings,
            ]
        )

    def _hash(self, path: Path) -> str:
        if path not in self._hashes:
            self._hashes[path] = _file_hash(path)
        return self._hashes[path]

    def _tool(self, name: str) -> tuple[str, str, str] | None:
        if name not in self._tools:
            path = shutil.which(name)
            self._tools[name] = _tool_identity(name, path) if path else None
        return self._tools[name]


def _tool_identity(name: str, path: str) -> tuple[str, str, str] | None:
    real = Path(path).resolve()
    with real.open("rb") as stream:
        wrapper = stream.read(2) == b"#!"
    version = ""
    if real.name == "qtchooser":
        # lconvert has no version switch; hash the tool selected by qtchooser.
        if (selected := _qtchooser_tool(real, name)) is None:
            return None
        version = _digest([str(selected), _file_hash(selected)])
    elif wrapper:
        # A wrapper can stay byte-identical across upgrades of the Qt or
        # PyQt implementation it loads. Probe only these indirect commands.
        option = "--version" if name.startswith("pyuic") else "-version"
        try:
            result = subprocess.run(
                [path, option], capture_output=True, timeout=5, check=False
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if result.returncode or not (result.stdout or result.stderr):
            return None
        version = sha256(result.stdout + result.stderr).hexdigest()
    contents = _digest([_file_hash(real), version])
    return str(Path(path).absolute()), str(real), contents


def _qtchooser_tool(chooser: Path, name: str) -> Path | None:
    try:
        result = subprocess.run(
            [str(chooser), "-print-env"],
            capture_output=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode:
        return None
    for line in os.fsdecode(result.stdout).splitlines():
        key, _, value = line.partition("=")
        if key == "QTTOOLDIR":
            executable = (Path(value.strip('"')) / name).resolve()
            if executable.is_file():
                return executable
    return None


def _file_hash(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _digest(data: object) -> str:
    serialized = json.dumps(data, sort_keys=True, default=str)
    return sha256(serialized.encode()).hexdigest()
