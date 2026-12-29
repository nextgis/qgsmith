# SPDX-License-Identifier: GPL-2.0-or-later

from pathlib import Path
from typing import NoReturn

from qgsmith.features.qgis.processes import ProcessError, list_processes

from .session import (
    PluginSession,
    SessionAction,
    SessionProcess,
    SessionUnavailable,
)


def plugin_session(profile: Path, package: str) -> PluginSession:
    """Construct the session service shared by plugin commands and watch."""
    return PluginSession(profile, package, _desktop_processes, _DevTools())


def _desktop_processes() -> tuple[SessionProcess, ...]:
    try:
        return tuple(
            SessionProcess(item.pid, item.title, item.profile)
            for item in list_processes()
        )
    except (OSError, ProcessError) as error:
        raise SessionUnavailable(
            f"Could not discover running QGIS processes: {error}"
        ) from error


class _DevTools:
    """Report the missing lifecycle transport in the current DevTools."""

    def check(self, process: SessionProcess, profile: Path) -> NoReturn:
        self._unavailable(process)

    def loaded(self, process: SessionProcess, package: str) -> NoReturn:
        self._unavailable(process)

    def apply(
        self, process: SessionProcess, package: str, action: SessionAction
    ) -> NoReturn:
        self._unavailable(process)

    @staticmethod
    def _unavailable(process: SessionProcess) -> NoReturn:
        raise SessionUnavailable(
            f"QGIS DevTools has no supported plugin lifecycle transport "
            f"for PID {process.pid}; no session action was sent."
        )
