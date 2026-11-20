"""Coordinate candidate discovery, validation, and cache persistence."""

from collections.abc import Iterable
from dataclasses import replace
from typing import Protocol

from qgsmith.features.qgis.discovery.providers import QgisDiscoveryProvider
from qgsmith.features.qgis.models import (
    QgisCandidate,
    QgisCommand,
    QgisEnvironment,
)
from qgsmith.features.qgis.probe import QgisProbeError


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

    def discover(self) -> tuple[QgisEnvironment, ...]:
        """Return unique valid environments, skipping invalid candidates."""
        candidates = self._candidates()
        process_commands = tuple(
            candidate.command
            for candidate in candidates
            if self._is_process_candidate(candidate)
        )
        return self._environments(candidates, process_commands)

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

    def _environments(
        self,
        candidates: list[QgisCandidate],
        process_commands: tuple[QgisCommand, ...],
    ) -> tuple[QgisEnvironment, ...]:
        environments: list[QgisEnvironment] = []
        seen_environments: set[tuple[str, str, str]] = set()
        for candidate in candidates:
            if self._is_process_candidate(candidate):
                continue
            self._append_environment(
                environments, seen_environments, candidate, process_commands
            )
        return tuple(environments)

    def _append_environment(
        self,
        environments: list[QgisEnvironment],
        seen_environments: set[tuple[str, str, str]],
        candidate: QgisCandidate,
        process_commands: tuple[QgisCommand, ...],
    ) -> None:
        try:
            environment = self._probe.probe(candidate)
        except QgisProbeError:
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
        if key not in seen_environments:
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
