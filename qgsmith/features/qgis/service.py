"""Coordinate fresh candidate discovery and validation."""

from collections.abc import Iterable
from dataclasses import dataclass, replace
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
                f"  - {candidate.command.executable} "
                f"({candidate.source}, {candidate.environment_type.value})"
            )
        lines.append(f"Validated environments: {len(self.environments)}")
        for environment in self.environments:
            lines.append(
                f"  - QGIS {environment.version} at "
                f"{environment.command.executable}"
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

    def discover_with_report(
        self, *, distinct_launchers: bool = False
    ) -> DiscoveryReport:
        """Probe installations; optionally keep every distinct launcher."""
        candidates = self._candidates()
        process_commands = tuple(
            candidate.command
            for candidate in candidates
            if self._is_process_candidate(candidate)
        )
        environments: list[QgisEnvironment] = []
        failures: list[str] = []
        seen_environments: set[tuple[str, str, str]] = set()
        for candidate in candidates:
            if self._is_process_candidate(candidate):
                continue
            self._append_environment(
                environments,
                seen_environments,
                candidate,
                process_commands,
                failures,
                distinct_launchers=distinct_launchers,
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
            candidate
            for candidate in self._candidates()
            if not candidate.is_process
        )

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
                    "select a unique version or distribution"
                )
            if matching_launchers:
                match = matching_launchers[0]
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
        environment = self._probe.probe(match)
        return replace(
            environment,
            process_command=self._matching_process_command(
                environment.command,
                tuple(item.command for item in candidates if item.is_process),
            ),
        )

    def _candidates(self) -> list[QgisCandidate]:
        candidates: list[QgisCandidate] = []
        seen_commands: set[tuple[str, tuple[str, ...]]] = set()
        for provider in self._providers:
            for candidate in provider.discover():
                self._append_candidate(candidates, seen_commands, candidate)
        return candidates

    @staticmethod
    def _append_candidate(
        candidates: list[QgisCandidate],
        seen_commands: set[tuple[str, tuple[str, ...]]],
        candidate: QgisCandidate,
    ) -> None:
        key = (
            str(candidate.command.executable.resolve()),
            candidate.command.arguments,
        )
        if key not in seen_commands:
            seen_commands.add(key)
            candidates.append(candidate)

    def _append_environment(
        self,
        environments: list[QgisEnvironment],
        seen_environments: set[tuple[str, str, str]],
        candidate: QgisCandidate,
        process_commands: tuple[QgisCommand, ...],
        failures: list[str],
        *,
        distinct_launchers: bool,
    ) -> None:
        try:
            environment = self._probe.probe(candidate)
        except QgisProbeError as error:
            failures.append(f"{candidate.command.executable}: {error}")
            return
        environment = replace(
            environment,
            process_command=self._matching_process_command(
                candidate.command, process_commands
            ),
        )
        key = (
            str(environment.prefix.resolve()),
            environment.version,
            environment.environment_type.value,
        )
        if distinct_launchers or key not in seen_environments:
            seen_environments.add(key)
            environments.append(environment)

    @staticmethod
    def _is_process_candidate(candidate: QgisCandidate) -> bool:
        return candidate.is_process

    @staticmethod
    def _matching_process_command(
        qgis_command: QgisCommand,
        process_commands: tuple[QgisCommand, ...],
    ) -> QgisCommand | None:
        qgis_directory = qgis_command.executable.resolve().parent
        for process_command in process_commands:
            if process_command.executable.resolve().parent == qgis_directory:
                return process_command
        return None
