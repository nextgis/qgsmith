# SPDX-License-Identifier: GPL-2.0-or-later

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class SessionProcess:
    """Identify a desktop process and its known profile path or name."""

    pid: int
    title: str | None
    profile: str | Path | None


class SessionAction(str, Enum):
    LOAD = "load"
    UNLOAD = "unload"
    RELOAD = "reload"


class SessionError(RuntimeError):
    """Report a known failure communicating with the QGIS session."""


class SessionUnavailable(SessionError):
    """Report that no action has been sent to the QGIS session."""


class SessionOutcomeUnknown(SessionError):
    """Report lost confirmation after dispatch. Never retry this action."""


class ProcessSelectionError(ValueError):
    """Report an invalid or ambiguous process selection."""


class SessionTransport(Protocol):
    """Require verified process identity and acknowledged plugin actions."""

    def check(self, process: SessionProcess, profile: Path) -> None:
        """Verify availability and the full profile identity without acting.

        Raise SessionUnavailable when the target or its profile cannot be
        verified. A profile name alone does not distinguish profiles.
        """
        ...

    def loaded(self, process: SessionProcess, package: str) -> bool:
        """Return the confirmed state, or raise SessionError."""
        ...

    def apply(
        self, process: SessionProcess, package: str, action: SessionAction
    ) -> None:
        """Dispatch once; return only after confirmation from the host.

        Raise SessionUnavailable before dispatch, SessionOutcomeUnknown if
        confirmation is lost after dispatch, or SessionError on rejection.
        Do not reconnect to a different process or replay the command.
        """
        ...


class PluginSession:
    """Select and operate on the running QGIS session for a plugin profile."""

    def __init__(
        self,
        profile: Path,
        package: str,
        processes: Callable[[], Iterable[SessionProcess]],
        transport: SessionTransport,
    ) -> None:
        self._profile = profile.resolve()
        self._package = package
        self._processes = processes
        self._transport = transport

    def select(
        self,
        pid: int | None = None,
        *,
        choose: Callable[[tuple[SessionProcess, ...]], SessionProcess]
        | None = None,
    ) -> SessionProcess | None:
        """Return the selected candidate, or None for confirmed absence.

        Processes with an unknown profile remain candidates until the
        transport verifies their profile. Explicit unmatched PIDs are errors.
        """
        candidates = tuple(
            sorted(
                (
                    process
                    for process in self._processes()
                    if self._matches(process.profile)
                ),
                key=lambda process: process.pid,
            )
        )
        if pid is not None:
            for candidate in candidates:
                if candidate.pid == pid:
                    return candidate
            raise ProcessSelectionError(
                f"PID {pid} is not a QGIS process for {self._profile}."
            )
        if len(candidates) <= 1:
            return candidates[0] if candidates else None
        if choose is None:
            labels = "; ".join(
                f"{item.pid}: {item.title or 'Unknown window'}"
                for item in candidates
            )
            raise ProcessSelectionError(
                f"Multiple QGIS processes ({labels}); specify --pid."
            )
        selected = choose(candidates)
        if selected not in candidates:
            raise ProcessSelectionError("Choose one of the listed processes.")
        return selected

    def check(self, process: SessionProcess) -> None:
        """Verify availability before a compound operation changes files."""
        self._transport.check(process, self._profile)

    def loaded(self, process: SessionProcess) -> bool:
        """Read confirmed state from the selected process."""
        self.check(process)
        loaded = self._transport.loaded(process, self._package)
        if not isinstance(loaded, bool):
            raise SessionUnavailable(
                f"Plugin state is unknown in PID {process.pid}; "
                "no session action was sent."
            )
        return loaded

    def run(self, process: SessionProcess, action: SessionAction) -> None:
        """Perform one requested action, including when called by watch.

        Pin the selected process across watch cycles. If confirmation is
        lost, report the unknown result and do not replay the same cycle.
        """
        self.check(process)
        self._transport.apply(process, self._package, action)

    def _matches(self, profile: str | Path | None) -> bool:
        if not profile:
            return True
        path = Path(profile)
        if path.is_absolute():
            return path.resolve() == self._profile
        return str(profile) == self._profile.name
