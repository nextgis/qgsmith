"""Select a discovered QGIS runtime without terminal I/O."""

from collections.abc import Callable
from pathlib import Path

from .distribution import environment_distribution
from .models import QgisCommand, QgisEnvironment


class QgisSelectionError(RuntimeError):
    """No unambiguous QGIS environment could be selected."""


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
        choose: Callable[[tuple[QgisEnvironment, ...]], QgisEnvironment | None]
        | None = None,
    ) -> QgisEnvironment:
        """Match a path (including symlinks), exact version or distribution."""
        environments = self._environments
        if selection is not None:
            path = Path(selection).resolve()
            matches = tuple(
                env
                for env in environments
                if env.command.executable.resolve() == path
                or env.version == selection
                or environment_distribution(env) == selection
            )
            if not matches:
                raise QgisSelectionError(
                    f"No QGIS runtime matches '{selection}'"
                )
            if len(matches) > 1:
                raise QgisSelectionError(
                    f"Ambiguous QGIS selection '{selection}'; pass --qgis "
                    "with a unique executable path or distribution"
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
            raise QgisSelectionError(
                "Multiple QGIS runtimes found; pass --qgis "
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
