"""Persistent cache for successfully validated QGIS environments."""

import json
from pathlib import Path

from qgsmith.features.qgis.models import QgisEnvironment
from qgsmith.infrastructure.filesystem.text import AtomicTextWriter


class QgisEnvironmentCache:
    """Own the persistent cache of validated project QGIS environments."""

    def __init__(
        self, project_root: Path, writer: AtomicTextWriter | None = None
    ):
        self._path = project_root / ".qgsmith" / "qgis.json"
        self._writer = writer or AtomicTextWriter()

    @property
    def path(self) -> Path:
        """Return the fixed cache location."""
        return self._path

    def write(self, environments: tuple[QgisEnvironment, ...]) -> Path:
        """Fully replace the cache with validated environments."""
        content = json.dumps(
            {
                "environments": [
                    environment.to_dict() for environment in environments
                ]
            },
            indent=2,
        )
        self._writer.write(self._path, f"{content}\n")
        return self._path

    def read(self) -> tuple[QgisEnvironment, ...]:
        """Read the QGIS cache, rejecting malformed data."""
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError as error:
            raise RuntimeError(
                "No QGIS cache found; run `qgsmith qgis detect` first"
            ) from error
        except json.JSONDecodeError as error:
            raise RuntimeError(f"Invalid QGIS cache: {self._path}") from error
        environments = (
            data.get("environments") if isinstance(data, dict) else None
        )
        if not isinstance(environments, list) or not all(
            isinstance(value, dict) for value in environments
        ):
            raise RuntimeError(f"Invalid QGIS cache: {self._path}")
        try:
            return tuple(
                QgisEnvironment.from_dict(value) for value in environments
            )
        except ValueError as error:
            raise RuntimeError(f"Invalid QGIS cache: {self._path}") from error
