# SPDX-License-Identifier: GPL-2.0-or-later

"""Select a discovered QGIS runtime without terminal I/O."""

import re
from collections.abc import Callable
from pathlib import Path

from .distribution import environment_distribution
from .models import QgisCommand, QgisEnvironment

_FLATPAK_SELECTOR = re.compile(r"[\w.-]+:[\w.-]+\.[\w.-]+/[\w.-]+/[\w.-]+")


def is_flatpak_selector(value: str) -> bool:
    """Recognize an installation name and Flatpak app/arch/branch ref."""
    return _FLATPAK_SELECTOR.fullmatch(value) is not None


class QgisSelectionError(RuntimeError):
    """No unambiguous QGIS environment could be selected."""


class QgisSelectorInputError(QgisSelectionError):
    """An explicit selector is invalid or cannot identify one installation."""


def same_command(first: QgisCommand, second: QgisCommand) -> bool:
    """Compare launcher paths and arguments, including Flatpak app IDs."""
    return (
        first.arguments == second.arguments
        and first.executable.resolve() == second.executable.resolve()
    )


class QgisEnvironmentSelector:
    """Resolve an explicit selector, saved command, or caller's choice."""

    def __init__(self, environments: tuple[QgisEnvironment, ...]):
        self._environments = environments

    def select(
        self,
        selection: str | None = None,
        *,
        preferred: QgisCommand | None = None,
        selector_hint: str = "--qgis",
        choose: Callable[[tuple[QgisEnvironment, ...]], QgisEnvironment | None]
        | None = None,
    ) -> QgisEnvironment:
        """Match a launcher path, Flatpak selector, version or distribution."""
        environments = self._environments
        if selection is not None:
            path = (
                None
                if is_flatpak_selector(selection)
                else Path(selection).resolve()
            )
            matches = tuple(
                env
                for env in environments
                if selection == env.command.flatpak_selector
                or (
                    path is not None
                    and env.command.executable.resolve() == path
                )
                or selection in env.command.arguments[-1:]
                or _matches_version(env.version, selection)
                or environment_distribution(env) == selection
            )
            if not matches:
                raise QgisSelectorInputError(
                    f"No QGIS runtime matches '{selection}'"
                )
            if len(matches) > 1:
                raise QgisSelectorInputError(
                    f"Ambiguous QGIS selection '{selection}'; specify "
                    "a unique launcher path, Flatpak selector, "
                    "version or distribution"
                )
            return matches[0]
        if not environments:
            raise QgisSelectionError(
                "No usable QGIS runtime found; run `qgsmith qgis list`"
            )
        if preferred is not None:
            matches = tuple(
                env
                for env in environments
                if same_command(env.command, preferred)
            )
            if len(matches) == 1:
                return matches[0]
        if len(environments) == 1:
            return environments[0]
        if choose is None:
            raise QgisSelectorInputError(
                f"Multiple QGIS runtimes found; specify {selector_hint} "
                "with a unique selector"
            )
        selected = choose(environments)
        if selected is None:
            raise QgisSelectionError("QGIS environment selection cancelled")
        if selected not in environments:
            raise QgisSelectionError(
                "Choose one of the listed QGIS environments"
            )
        return selected


def _matches_version(version: str, selection: str) -> bool:
    if version == selection:
        return True
    requested = re.fullmatch(r"\d+(?:\.\d+){1,2}", selection)
    actual = re.match(r"\d+(?:\.\d+){1,2}", version)
    return bool(
        requested
        and actual
        and (actual[0] == selection or actual[0].startswith(f"{selection}."))
    )
