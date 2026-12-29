# SPDX-License-Identifier: GPL-2.0-or-later

"""Structural management of the qgsmith-owned Ruff project configuration."""

from pathlib import Path

from tomlkit import document, dumps, parse, table
from tomlkit.exceptions import ParseError

from qgsmith.infrastructure.filesystem.text import AtomicTextWriter

from .pre_commit_template import (
    QGSMITH_RUFF_CONFIGURATION,
)


class RuffConfigError(ValueError):
    """Raised when a project pyproject.toml cannot be merged safely."""


class RuffConfigurator:
    """Own qgsmith-managed Ruff values in a project pyproject.toml."""

    def __init__(
        self, project_root: Path, writer: AtomicTextWriter | None = None
    ):
        self._path = project_root / "pyproject.toml"
        self._writer = writer or AtomicTextWriter()

    def update(self) -> Path:
        """Merge the qgsmith Ruff profile and retain unrelated TOML values."""
        self._writer.write(self._path, self.render())
        return self._path

    @property
    def path(self) -> Path:
        """Return the project configuration file managed by this service."""
        return self._path

    def render(self) -> str:
        """Return the merged Ruff configuration without writing it."""
        return dumps(self._desired())

    def configured(self) -> bool:
        """Check owned values, ignoring TOML formatting and comments."""
        return (
            self.path.is_file()
            and self._read().unwrap() == self._desired().unwrap()
        )

    def _desired(self):
        configuration = self._read()
        ruff = self._table(self._table(configuration, "tool"), "ruff")
        self._update_ruff_table(ruff)
        return configuration

    def _read(self):
        if not self._path.exists():
            return document()
        try:
            return parse(self._path.read_text(encoding="utf-8"))
        except ParseError as error:
            raise RuffConfigError(f"Invalid TOML in {self._path}") from error

    @staticmethod
    def _table(parent, key: str):
        value = parent.get(key)
        if value is None:
            value = table()
            parent[key] = value
        if not hasattr(value, "get"):
            raise RuffConfigError(f"TOML value '{key}' must be a table")
        return value

    def _update_ruff_table(self, ruff) -> None:
        ruff["target-version"] = QGSMITH_RUFF_CONFIGURATION["target-version"]
        ruff["line-length"] = QGSMITH_RUFF_CONFIGURATION["line-length"]
        lint = self._table(ruff, "lint")
        lint_preset = QGSMITH_RUFF_CONFIGURATION["lint"]
        lint["select"] = lint_preset["select"]
        mccabe = self._table(lint, "mccabe")
        mccabe["max-complexity"] = lint_preset["mccabe"]["max-complexity"]
        tidy_imports = self._table(lint, "flake8-tidy-imports")
        banned_api = self._table(tidy_imports, "banned-api")
        self._update_banned_api(
            banned_api, lint_preset["flake8-tidy-imports"]["banned-api"]
        )
        formatter = self._table(ruff, "format")
        for key, value in QGSMITH_RUFF_CONFIGURATION["format"].items():
            formatter[key] = value

    @staticmethod
    def _update_banned_api(banned_api, preset) -> None:
        for module_name, configuration in preset.items():
            banned_api[module_name] = configuration
