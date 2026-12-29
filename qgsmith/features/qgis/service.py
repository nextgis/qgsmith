# SPDX-License-Identifier: GPL-2.0-or-later

"""Coordinate fresh candidate discovery and validation."""

import re
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol

from qgsmith.features.qgis.discovery.providers import (
    QgisDiscoveryProvider,
    QgisDiscoveryProviderFactory,
)
from qgsmith.features.qgis.models import (
    QgisCandidate,
    QgisCommand,
    QgisEnvironment,
    QgisEnvironmentType,
)
from qgsmith.features.qgis.probe import QgisProbe, QgisProbeError
from qgsmith.features.qgis.selection import (
    QgisSelectorInputError,
    same_command,
)


@dataclass(frozen=True)
class DiscoveryReport:
    """Human-readable summary of one discovery run."""

    candidates: tuple[QgisCandidate, ...]
    environments: tuple[QgisEnvironment, ...]
    failures: tuple[str, ...] = ()

    def lines(self) -> list[str]:
        lines = [f"Candidates discovered: {len(self.candidates)}"]
        for candidate in self.candidates:
            lines.append(
                f"  - {' '.join(candidate.command.invocation())} "
                f"({candidate.source}, {candidate.environment_type.value})"
            )
        lines.append(f"Validated environments: {len(self.environments)}")
        for environment in self.environments:
            lines.append(
                f"  - QGIS {environment.version} at "
                f"{' '.join(environment.command.invocation())}"
            )
        if self.failures:
            lines.append("Failures:")
            lines.extend(f"  - {failure}" for failure in self.failures)
        return lines


class QgisCandidateProbe(Protocol):
    """Validate a candidate without coupling to subprocess details."""

    def probe(self, candidate: QgisCandidate) -> QgisEnvironment:
        """Return metadata or raise ``QgisProbeError``."""
        ...


class QgisDiscoveryService:
    """Discover and validate QGIS runtimes from a set of providers."""

    def __init__(
        self,
        providers: Iterable[QgisDiscoveryProvider],
        probe: QgisCandidateProbe,
    ):
        self._providers = tuple(providers)
        self._probe = probe

    @classmethod
    def for_current_platform(cls) -> "QgisDiscoveryService":
        """Use the platform's discovery providers and runtime probe."""
        return cls(
            QgisDiscoveryProviderFactory().for_current_platform(), QgisProbe()
        )

    def discover_with_report(self) -> DiscoveryReport:
        """Probe each discovered installation and report failures."""
        candidates = self._candidates()
        process_commands = tuple(
            candidate.command
            for candidate in candidates
            if candidate.is_process
        )
        environments: list[QgisEnvironment] = []
        failures: list[str] = []
        for candidate in self._desktop_candidates(candidates):
            try:
                environment = self._probe.probe(candidate)
            except QgisProbeError as error:
                launcher = " ".join(candidate.command.invocation())
                failures.append(f"{launcher}: {error}")
                continue
            environments.append(
                self._with_process(environment, process_commands)
            )
        return DiscoveryReport(
            candidates=tuple(candidates),
            environments=tuple(environments),
            failures=tuple(failures),
        )

    def discover(self) -> tuple[QgisEnvironment, ...]:
        return self.discover_with_report().environments

    def installations(self) -> tuple[QgisCandidate, ...]:
        """List installation launchers without probing or persisting them."""
        return tuple(
            replace(item, version=_installed_version(item.command))
            for item in self.numbered_installations()
        )

    def numbered_installations(self) -> tuple[QgisCandidate, ...]:
        """Number launchers before probing so failures cannot shift rows."""
        return tuple(
            sorted(
                self._desktop_candidates(self._candidates()),
                key=lambda item: (
                    item.command.flatpak_selector is not None,
                    item.command.installation_selector,
                ),
            )
        )

    def probe_flatpak(self, selector: str) -> QgisEnvironment:
        """Probe exactly the installed Flatpak ref named by the selector."""
        for candidate in self._candidates():
            if candidate.command.flatpak_selector == selector:
                return self._probe.probe(candidate)
        raise QgisSelectorInputError(f"No QGIS runtime matches '{selector}'")

    def probe_command(self, command: QgisCommand) -> QgisEnvironment:
        """Probe a discovered or explicitly supplied installation launcher."""
        candidates = self._candidates()
        match = next(
            (
                item
                for item in candidates
                if same_command(item.command, command)
            ),
            None,
        )
        if match is None and not command.arguments:
            path = command.executable.resolve()
            matching_launchers = [
                candidate
                for candidate in candidates
                if candidate.command.executable.resolve() == path
            ]
            if len(matching_launchers) > 1:
                raise QgisSelectorInputError(
                    f"Multiple QGIS installations use {command.executable}; "
                    "select a unique Flatpak selector, version or distribution"
                )
            if matching_launchers:
                match = matching_launchers[0]
        if match is None and command.arguments[:1] == ("run",):
            match = self._find_unscoped_flatpak(command, candidates)
        if match is None:
            if not command.executable.is_file():
                raise QgisProbeError(
                    f"QGIS executable not found: {command.executable}"
                )
            name = command.executable.stem.lower()
            kind = (
                QgisEnvironmentType.NEXTGIS
                if name.startswith("ngqgis")
                else QgisEnvironmentType.NATIVE
            )
            match = QgisCandidate(command, "Explicit path", kind)
        return self._with_process(
            self._probe.probe(match),
            tuple(item.command for item in candidates if item.is_process),
        )

    def _candidates(self) -> list[QgisCandidate]:
        candidates: list[QgisCandidate] = []
        seen_commands: dict[tuple[str, tuple[str, ...]], int] = {}
        for provider in self._providers:
            for candidate in provider.discover():
                self._append_candidate(candidates, seen_commands, candidate)
        return candidates

    @staticmethod
    def _desktop_candidates(
        candidates: list[QgisCandidate],
    ) -> Iterable[QgisCandidate]:
        commands = {candidate.command for candidate in candidates}
        for candidate in candidates:
            if candidate.is_process:
                continue
            if (
                QgisDiscoveryService._public_launcher(candidate.command)
                in commands
            ):
                continue
            yield candidate

    @staticmethod
    def _public_launcher(command: QgisCommand) -> QgisCommand | None:
        # A Windows installation can ship a launcher and its companion binary.
        path = command.executable
        if path.name.lower() not in {
            "qgis-bin.exe",
            "qgis-ltr-bin.exe",
            "ngqgis-bin.exe",
        }:
            return None
        launcher = path.with_name(path.stem[:-4] + path.suffix)
        return QgisCommand(launcher, command.arguments)

    @staticmethod
    def _append_candidate(
        candidates: list[QgisCandidate],
        seen_commands: dict[tuple[str, tuple[str, ...]], int],
        candidate: QgisCandidate,
    ) -> None:
        key = (
            str(candidate.command.executable.resolve()),
            candidate.command.arguments,
        )
        index = seen_commands.get(key)
        if index is None:
            seen_commands[key] = len(candidates)
            candidates.append(candidate)
        elif (
            candidates[index].environment_type is QgisEnvironmentType.NATIVE
            and candidate.environment_type is not QgisEnvironmentType.NATIVE
        ):
            candidates[index] = candidate

    @staticmethod
    def _find_unscoped_flatpak(
        command: QgisCommand, candidates: list[QgisCandidate]
    ) -> QgisCandidate:
        # Older saved commands contain the app ID but no installation scope.
        # Never redirect a pinned command if its installation disappeared.
        matches = [
            item
            for item in candidates
            if command.flatpak_selector is None
            and item.command.flatpak_selector is not None
            and item.command.executable.resolve()
            == command.executable.resolve()
            and item.command.arguments[-1] == command.arguments[-1]
        ]
        if len(matches) == 1:
            return matches[0]
        if matches:
            raise QgisSelectorInputError(
                "Multiple QGIS Flatpak installations match "
                f"{command.arguments[-1]}; "
                "select a scoped Flatpak selector from `qgsmith qgis list`"
            )
        raise QgisProbeError(
            f"QGIS Flatpak installation not found: "
            f"{command.flatpak_selector or command.arguments[-1]}"
        )

    @staticmethod
    def _with_process(
        environment: QgisEnvironment,
        process_commands: tuple[QgisCommand, ...],
    ) -> QgisEnvironment:
        qgis_command = environment.command
        if qgis_command.arguments[:1] == ("run",):
            return environment
        qgis_directory = qgis_command.executable.resolve().parent
        qgis_name = qgis_command.executable.stem.lower().removesuffix("-bin")
        _, _, channel = qgis_name.partition("-")
        process_names = ("ngqgis_process", "qgis_process")
        if not qgis_name.startswith("ngqgis"):
            process_names = process_names[::-1]
        if channel:
            process_names = tuple(
                f"{name}-{channel}" for name in process_names
            )
        commands_by_name = {
            command.executable.stem.lower(): command
            for command in process_commands
            if command.executable.resolve().parent == qgis_directory
        }
        process = next(
            (
                commands_by_name[name]
                for name in process_names
                if name in commands_by_name
            ),
            None,
        )
        return replace(environment, process_command=process)


def _installed_version(command: QgisCommand) -> str | None:
    """Read the installed core library version without starting QGIS."""
    try:
        selector = command.flatpak_selector
        if selector:
            _, ref = selector.split(":", 1)
            result = subprocess.run(
                [
                    command.executable,
                    "info",
                    command.arguments[1],
                    "--show-location",
                    ref,
                ],
                capture_output=True,
                text=True,
                timeout=3,
                check=True,
            )
            location = Path(result.stdout.strip())
            if not location.is_absolute():
                return None
            prefix = location / "files"
        else:
            launcher = command.executable.resolve(strict=True)
            if launcher.parent.name != "bin":
                return None
            prefix = launcher.parent.parent
        versions = set()
        for directory in (prefix / "lib", prefix / "lib64"):
            for library in directory.glob("lib*qgis_core.so.*"):
                match = re.fullmatch(
                    r"lib(?:ng)?qgis_core\.so\.(\d+\.\d+\.\d+)", library.name
                )
                if match and library.is_file():
                    versions.add(match[1])
        return versions.pop() if len(versions) == 1 else None
    except (OSError, RuntimeError, subprocess.SubprocessError, UnicodeError):
        return None
